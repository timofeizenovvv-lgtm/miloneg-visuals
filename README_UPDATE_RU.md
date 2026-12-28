# MILONEG VISUALS — GitHub-ready project 2.11.2

Этот архив подготовлен для замены файлов в корне существующего GitHub-репозитория `miloneg-visuals`.

## Что является основным исходником

`miloneg_visuals.pyw` основан на последнем загруженном пользователем `miloneg_visuals (9).pyw`. Сохранены исходные разделы, обработчики, горячие клавиши F7–F11 и системные инструменты. Добавлены отдельная вкладка «Процессы» (GAMESET), проверяемое process affinity для отдельных игр, выбор файла `settings_steam_*.dat` в настройках ROB RUN и фоновое сканирование USB-контроллеров.

## Навигация 2.11.2

Заголовок системной группы сокращён до «ОПТИМИЗАЦИЯ». Внутри неё визуальный порядок: Оптимизация ROB RUN → Оптимизация ПК → Оптимизация устройств → Оптимизация BIOS → Звук → Прочее → Процессы. Внутренние индексы сохранены: Аккаунт — 10, Процессы — 11.

## Шрифт

В `assets/fonts` добавлены `Comfortaa-Regular.ttf`, `Comfortaa-Bold.ttf` и лицензия OFL. Исходник загружает их через `QFontDatabase` из `assets/fonts` до построения интерфейса. При запуске `.pyw` держите папку `assets` рядом с исходником.

## Файлы проекта

- `miloneg_visuals.pyw` — основной исходник.
- `assets/` — звезда, значок приложения и шрифты.
- `requirements.txt` — зависимости для запуска `.pyw`.
- `requirements-build.txt` — зависимости для GitHub Actions / PyInstaller.
- `.github/workflows/build-release.yml` — автоматическая сборка Windows EXE и Setup при создании тега `v*`.
- `Setup_MILONEG_VISUALS.iss.template` — онлайн-установщик. Для ZIP используется `ArchiveExtraction=full`.
- `version_info.txt` — версия Windows-файла 2.11.2.
- `tools/validate_project.py` — статические проверки перед сборкой.

## Загрузка в существующий репозиторий

1. Сделайте резервную копию текущей папки проекта.
2. Распакуйте этот ZIP **в корень локального репозитория** `miloneg-visuals`, соглашаясь на замену одноимённых файлов.
3. Не удаляйте скрытую папку `.git`.
4. Откройте GitHub Desktop, проверьте список Changes, создайте commit и нажмите Push origin.
5. На GitHub создайте Release с тегом `v2.11.2`, Target `main`.
6. GitHub Actions проверит исходник и ресурсы, выполнит unit-тесты, Windows affinity smoke и GUI smoke, соберёт `milonegvisuals.exe` в onedir-папке, проверит корневую структуру ZIP, соберёт `milonegvisuals_Setup.exe` и прикрепит оба файла к Release.
7. Используйте Setup только после успешной зелёной сборки Actions.

**Не загружайте этот исходный GitHub ZIP как payload в Release вручную.** Workflow сам создаёт Release ZIP с собранным Windows-приложением и правильной структурой для Inno Setup.

## Локальный запуск `.pyw`

```powershell
python -m pip install -r requirements.txt
pythonw.exe .\miloneg_visuals.pyw
```

Для GitHub Actions вручную зависимости ставить не нужно: workflow использует Python 3.12 x64 и `requirements-build.txt`.

## Статическая проверка

```powershell
python tools\validate_project.py 2.11.2
python -m py_compile miloneg_visuals.pyw
```

Статическая проверка не заменяет тест на Windows. GitHub Actions также запускает Windows affinity smoke test на отдельном временном процессе, проверяет чтение записанной маски и возвращает исходную; Qt GUI smoke проверяет построение страниц, выбор ROB RUN settings-файла и неблокирующий USB-поиск. После сборки всё равно проверьте на своём ПК: загрузку Comfortaa, горячие клавиши F7–F11, прицел поверх игры, открытие каждой страницы, выбор settings_steam_*.dat и действия, меняющие параметры Windows/ROB RUN.
