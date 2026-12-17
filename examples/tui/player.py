from __future__ import annotations

import asyncio
from dataclasses import dataclass
import os
from pathlib import Path
import sys
from threading import Lock
from time import monotonic

from rich.text import Text
from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.widgets import Button, Footer, Input, OptionList, Static
from zvuk_api import DeviceLimitExceeded, Stream, ZvukClient, ZvukError


@dataclass(frozen=True, slots=True)
class Track:
    id: str
    title: str
    artist: str
    duration: int

    @property
    def label(self) -> str:
        return f"{self.title} / {self.artist}" if self.artist else self.title


def clock(seconds: int | float) -> str:
    minutes, rest = divmod(max(0, int(seconds)), 60)
    return f"{minutes}:{rest:02d}"


class SenkoFlower(App):
    TITLE = "Project: Senko Flower"
    BINDINGS = [
        Binding("f2", "search_focus", "Поиск"),
        Binding("f6", "pause_audio", "Пауза"),
        Binding("escape", "stop_audio", "Стоп"),
        Binding("ctrl+q", "quit", "Выход", priority=True),
    ]
    CSS = """
    Screen { background: #161317; color: #f5eaf0; }
    #brand { height: 3; padding: 1 2; color: #ff8397; text-style: bold; }
    #search { height: 3; margin: 0 2; }
    #query { width: 1fr; }
    #find { margin-left: 1; }
    #results-status { height: 1; margin: 1 2 0 2; color: #c5afba; }
    #tracks { height: 1fr; margin: 0 2 1 2; border: round #593d4a; }
    #tracks:focus { border: round #f0748b; }
    #transport { height: 3; margin: 0 2; }
    #now { width: 1fr; height: 3; padding-right: 1; }
    #now-title { height: 1; color: #fff0f4; text-style: bold; text-overflow: ellipsis; }
    #now-status { height: 1; color: #c5afba; text-overflow: ellipsis; }
    #stop { margin-left: 1; }
    Footer { background: #281c25; }
    """

    def __init__(self, client: ZvukClient, audio) -> None:
        super().__init__()
        self.client = client
        self.audio = audio
        self.api_lock = Lock()
        self.tracks: list[Track] = []
        self.active: Track | None = None
        self.source_label = ""
        self.opened_at: float | None = None
        self.has_played = False

    def compose(self) -> ComposeResult:
        yield Static(f"✿  {self.TITLE}", id="brand")
        with Horizontal(id="search"):
            yield Input(placeholder="Трек или исполнитель", id="query")
            yield Button("Найти", id="find", variant="primary")
        yield Static("Введите запрос для поиска", id="results-status", markup=False)
        yield OptionList(id="tracks")
        with Horizontal(id="transport"):
            with Vertical(id="now"):
                yield Static("Трек не выбран", id="now-title", markup=False)
                yield Static("", id="now-status", markup=False)
            yield Button("Пауза", id="pause", disabled=True)
            yield Button("Стоп", id="stop", disabled=True)
        yield Footer()

    def on_mount(self) -> None:
        self.action_search_focus()
        self.set_interval(0.25, self.update_playback)

    def action_search_focus(self) -> None:
        self.query_one("#query", Input).focus()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self.start_search(event.value)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        match event.button.id:
            case "find":
                self.start_search(self.query_one("#query", Input).value)
            case "pause":
                self.action_pause_audio()
            case "stop":
                self.action_stop_audio()

    def start_search(self, query: str) -> None:
        query = query.strip()
        if not query:
            self.action_search_focus()
            return
        self.query_one("#results-status", Static).update("Ищем треки…")
        self.find_tracks(query)

    def search_api(self, query: str) -> list[Track]:
        with self.api_lock:
            items = self.client.search_tracks(query)
        return [
            Track(
                id=str(item["id"]),
                title=item.get("title") or "Без названия",
                artist=", ".join(artist["title"] for artist in item.get("artists") or [] if artist.get("title")),
                duration=item.get("duration") or 0,
            )
            for item in items if item.get("id")
        ]

    @work(exclusive=True, group="search")
    async def find_tracks(self, query: str) -> None:
        status = self.query_one("#results-status", Static)
        try:
            tracks = await asyncio.to_thread(self.search_api, query)
        except DeviceLimitExceeded:
            status.update("На аккаунте Звука достигнут лимит устройств")
            return
        except (ZvukError, OSError, ValueError):
            status.update("Поиск не удался. Повторите запрос.")
            return

        results = self.query_one("#tracks", OptionList)
        self.tracks = tracks
        results.clear_options()
        for track in tracks:
            line = Text(track.title, style="bold", overflow="ellipsis", no_wrap=True)
            if track.artist:
                line.append(f"  ·  {track.artist}", style="#d4b9c6")
            if track.duration:
                line.append(f"  ·  {clock(track.duration)}", style="#b699a7")
            results.add_option(line)
        if tracks:
            status.update(f"Треков найдено: {len(tracks)}")
            results.highlighted = 0
            results.focus()
        else:
            status.update("Треки не найдены")

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        track = self.tracks[event.option_index]
        self.reset_audio()
        self.active = track
        self.query_one("#stop", Button).disabled = False
        self.query_one("#now-title", Static).update(track.label)
        self.query_one("#now-status", Static).update("Получаем ссылку на аудио…")
        self.open_track(track)

    def stream_api(self, track_id: str) -> Stream:
        with self.api_lock:
            return self.client.stream_for(track_id)

    @work(exclusive=True, group="audio")
    async def open_track(self, track: Track) -> None:
        try:
            stream = await asyncio.to_thread(self.stream_api, track.id)
        except DeviceLimitExceeded:
            self.reset_audio("На аккаунте Звука достигнут лимит устройств")
            return
        except (ZvukError, OSError, ValueError):
            self.reset_audio("Звук не вернул доступную ссылку на аудио")
            return

        if not stream.url.startswith("https://"):
            self.reset_audio("Получена неподдерживаемая ссылка на аудио")
            return
        try:
            self.audio.pause = False
            self.audio.play(stream.url)
        except (OSError, RuntimeError, ValueError):
            self.reset_audio("Не удалось открыть аудио")
            return
        self.opened_at = monotonic()
        self.source_label = "Превью" if stream.is_preview else "Полный трек"
        self.query_one("#now-status", Static).update(f"{self.source_label} · Загрузка…")

    def update_playback(self) -> None:
        if self.opened_at is None:
            return
        elapsed = self.audio.time_pos
        if elapsed is None:
            if self.has_played and self.audio.idle_active:
                self.reset_audio("Воспроизведение завершено")
            elif not self.has_played and monotonic() - self.opened_at > 12:
                self.reset_audio("Не удалось загрузить аудио")
            return

        self.has_played = True
        self.query_one("#pause", Button).disabled = False
        duration = self.audio.duration
        position = f"{clock(elapsed)} / {clock(duration)}" if duration else clock(elapsed)
        state = "Пауза" if self.audio.pause else "Играет"
        self.query_one("#now-status", Static).update(f"{state} · {self.source_label} · {position}")

    def action_pause_audio(self) -> None:
        if self.has_played:
            self.audio.pause = not self.audio.pause
            self.query_one("#pause", Button).label = "Продолжить" if self.audio.pause else "Пауза"
            self.update_playback()

    def action_stop_audio(self) -> None:
        if self.active is not None:
            self.workers.cancel_group(self, "audio")
            self.reset_audio("Воспроизведение остановлено")

    def reset_audio(self, message: str = "") -> None:
        if self.opened_at is not None:
            self.audio.stop()
        self.opened_at = None
        self.active = None
        self.has_played = False
        pause = self.query_one("#pause", Button)
        pause.disabled = True
        pause.label = "Пауза"
        self.query_one("#stop", Button).disabled = True
        self.query_one("#now-status", Static).update(message)


def main() -> int:
    if sys.platform == "win32":
        os.environ["PATH"] = str(Path(sys.prefix)) + os.pathsep + os.environ.get("PATH", "")
    try:
        from mpv import MPV

        audio = MPV(config=False, video=False, ytdl=False, network_timeout=10, volume=65)
    except (ImportError, OSError, RuntimeError, ValueError):
        print("Не удалось запустить аудиодвижок. Запустите плеер через run-tui.bat.", file=sys.stderr)
        return 1

    try:
        try:
            client = ZvukClient()
        except (OSError, ValueError):
            print("Проверьте настройки подключения к Звуку.", file=sys.stderr)
            return 1
        SenkoFlower(client, audio).run()
    finally:
        audio.terminate()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
