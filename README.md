# Python SDK для Звука

Неофициальный клиент API Звука. Поддерживает поиск, карточки артистов, тексты песен, любимое, недавнее, персональный поток и получение ссылки на аудио. Требуется Python 3.10 или новее. Сторонних зависимостей для работы SDK нет.

## Установка

Установите пакет из каталога репозитория.

```powershell
python -m pip install .
python -m zvuk_api
```

## Примеры

```powershell
python -m zvuk_api search "Кино" --limit 5
python -m zvuk_api lyrics ID_ТРЕКА
python -m zvuk_api stream ID_ТРЕКА
```

Команда `stream` возвращает JSON с полями `url`, `is_preview` и `quality`. Например, ссылку можно передать в установленный `mpv`:

```powershell
$track = python -m zvuk_api stream ID_ТРЕКА | ConvertFrom-Json
mpv $track.url
```

### Терминальный плеер

[Пример на Textual](examples/tui) использует `ZvukClient` для поиска треков и воспроизводит аудио через libmpv. Чтобы запустить его на Windows x64, выполните команду из корня репозитория.

```powershell
.\examples\tui\run-tui.bat
```

## Вход в аккаунт

Для запросов от своего аккаунта задайте переменную окружения `ZVUK_BROWSER_TOKEN` со значением поля `token` из уже открытого профиля Звука. `python -m zvuk_api profile` проверит эту сессию. При таком входе SDK использует переданный токен без запроса на его обновление. Идентификатор устройства сохраняется между запусками, его также можно явно задать через `ZVUK_DEVICE_ID`.

Без входа доступны публичный поиск и превью. Доступ к полным трекам определяет Звук.

```python
from zvuk_api import ZvukClient

client = ZvukClient()
tracks = client.search_tracks("Кино", limit=5)
if tracks:
    stream = client.stream_for(tracks[0]["id"])
    print(stream.quality, stream.is_preview)
```

## Тесты

```powershell
python -m unittest discover -s tests -v
```

## Лицензия

[MIT](LICENSE).
