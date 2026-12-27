# MILONEG VISUALS — GitHub-ready project 2.10.9

Этот архив подготовлен для замены файлов в корне существующего GitHub-репозитория `miloneg-visuals`.

## Что является основным исходником

`miloneg_visuals.pyw` — загруженный пользователем файл `miloneg_visuals (9).pyw` (переименован в проекте в `miloneg_visuals.pyw`). Сохранены его функции, классы, обработчики, горячие клавиши и логика. Изменены только `APP_VERSION` и визуальные координаты пунктов бокового меню/подпись группы. Страницы, индексы, функции, сигналы и горячие клавиши не менялись.

Исходный файл включён без изменений. SHA-256 исходника: `35168309a1a04a7b490f1b64edad75ed0a3aa365b6633ae54f02232a09378902`.

## Навигация 2.10.9

Заголовок системной группы сокращён до «ОПТИМИЗАЦИЯ». Внутри неё визуальный порядок: Оптимизация ROB RUN → Оптимизация ПК → Оптимизация устройств → Оптимизация BIOS → Звук → Прочее. Внутренние индексы страниц и сигналы не изменялись.

## Шрифт

В `assets/fonts` добавлены `Comfortaa-Regular.ttf`, `Comfortaa-Bold.ttf` и лицензия OFL. Исходник загружает их через `QFontDatabase` из `assets/fonts` до построения интерфейса. При запуске `.pyw` держите папку `assets` рядом с исходником.

## Файлы проекта

- `miloneg_visuals.pyw` — основной исходник.
- `assets/` — звезда, значок приложения и шрифты.
- `requirements.txt` — зависимости для запуска `.pyw`.
- `requirements-build.txt` — зависимости для GitHub Actions / PyInstaller.
- `.github/workflows/build-release.yml` — автоматическая сборка Windows EXE и Setup при создании тега `v*`.
- `Setup_MILONEG_VISUALS.iss.template` — онлайн-установщик. Для ZIP используется `ArchiveExtraction=full`.
- `version_info.txt` — версия Windows-файла 2.10.9.
- `tools/validate_project.py` — статические проверки перед сборкой.

## Загрузка в существующий репозиторий

1. Сделайте резервную копию текущей папки проекта.
2. Распакуйте этот ZIP **в корень локального репозитория** `miloneg-visuals`, соглашаясь на замену одноимённых файлов.
3. Не удаляйте скрытую папку `.git`.
4. Откройте GitHub Desktop, проверьте список Changes, создайте commit и нажмите Push origin.
5. На GitHub создайте Release с тегом `v2.10.9`, Target `main`.
6. GitHub Actions проверит исходник и ресурсы, соберёт `milonegvisuals.exe` в onedir-папке, проверит корневую структуру ZIP, соберёт `milonegvisuals_Setup.exe` и прикрепит оба файла к Release.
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
python tools\validate_project.py 2.10.9
python -m py_compile miloneg_visuals.pyw
```

Статическая проверка не заменяет тест на Windows: после сборки проверьте запуск приложения, загрузку Comfortaa, горячие клавиши F7–F11, страницы, прицел поверх игры и действия, меняющие параметры Windows/ROB RUN.
