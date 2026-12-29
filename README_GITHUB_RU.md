# MILONEG VISUALS — GitHub-ready project 2.2.4 — latest user source

Этот архив подготовлен для замены файлов в корне существующего GitHub-репозитория `miloneg-visuals`.

## Что является основным исходником

`miloneg_visuals.pyw` основан на последнем загруженном пользователем `miloneg_visuals (9).pyw`. Сохранены существующие функции и обработчики; дополнительно интегрированы вкладка GAMESET, исправления выбора ROB RUN settings-файла, фоновый USB-поиск и стабильная навигация аккаунта/процессов. Горячие клавиши F7–F11 сохранены.

## Навигация 2.2.4

Заголовок системной группы сокращён до «ОПТИМИЗАЦИЯ». Внутри неё визуальный порядок: Оптимизация ROB RUN → Оптимизация ПК → Оптимизация устройств → Оптимизация BIOS → Звук → Прочее → Процессы. Внутренние индексы страниц и сигналы сохранены; «Аккаунт» остаётся на индексе 10, «Процессы» — на индексе 11.

## Новая вкладка «Процессы» (GAMESET)

- Топология физических ядер и логических процессоров Windows.
- Отдельный профиль и переключатель применения для каждой добавленной EXE-игры.
- Режимы «Первые потоки ядер», «Только Hyper-Threading», «Выбрать все» и «Очистить».
- Строгий контроль, задержка после запуска и исключение первого физического ядра из маски конкретной игры.
- Запись реальной process affinity mask и чтение её обратно для проверки; CPU Sets используется дополнительно, когда доступен. Для многогруппового процесса профиль безопасно отклоняется, если нельзя гарантировать жёсткую маску для существующих потоков.
- Сохранение исходной маски и восстановление при отключении GAMESET / удалении профиля / закрытии приложения.

Переключатели управляют доступностью логических потоков для выбранного игрового процесса. Это не физическое выключение ядра для всей Windows и не изменение BIOS/UEFI.

## Шрифт

В `assets/fonts` добавлены `Comfortaa-Regular.ttf`, `Comfortaa-Bold.ttf` и лицензия OFL. Исходник загружает их через `QFontDatabase` из `assets/fonts` до построения интерфейса. При запуске `.pyw` держите папку `assets` рядом с исходником.

## Файлы проекта

- `miloneg_visuals.pyw` — основной исходник.
- `assets/` — звезда, значок приложения и шрифты.
- `requirements.txt` — зависимости для запуска `.pyw`.
- `requirements-build.txt` — зависимости для GitHub Actions / PyInstaller.
- `.github/workflows/build-release.yml` — автоматическая сборка Windows EXE и Setup при создании тега `v*`.
- `Setup_MILONEG_VISUALS.iss.template` — онлайн-установщик. Для ZIP используется `ArchiveExtraction=full`.
- `version_info.txt` — версия Windows-файла 2.2.4.
- `tools/validate_project.py` — статические проверки перед сборкой.
- `tools/windows_affinity_smoke.py` — реальный Windows-тест применения и отката affinity временного процесса.
- `tools/windows_gui_smoke.py` — запуск всех 12 страниц в Qt offscreen, тест лицензии, выбора ROB RUN файла, режима HT/SMT и неблокирующего USB-поиска. USB smoke test использует отдельный пул задач, не зависящий от общей фоновой очереди приложения.

## Загрузка в существующий репозиторий

1. Сделайте резервную копию текущей папки проекта.
2. Распакуйте этот ZIP **в корень локального репозитория** `miloneg-visuals`, соглашаясь на замену одноимённых файлов.
3. Не удаляйте скрытую папку `.git`.
4. Откройте GitHub Desktop, проверьте список Changes, создайте commit и нажмите Push origin.
5. На GitHub создайте Release с тегом `v2.2.4`, Target `main`.
6. GitHub Actions проверит исходник и ресурсы, запустит unit-тесты, Windows process-affinity smoke test и Qt GUI smoke test (USB-тест изолирован от общей очереди), соберёт `milonegvisuals.exe` в onedir-папке, проверит корневую структуру ZIP, соберёт `milonegvisuals_Setup.exe` и прикрепит оба файла к Release.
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
python tools\validate_project.py 2.2.4
python -m unittest discover -s tests -v
python -m py_compile miloneg_visuals.pyw
```

Native Windows affinity smoke test и Qt GUI smoke test запускаются в GitHub Runner перед сборкой. После релиза дополнительно вручную проверьте прицел, F7–F11, папку ROB RUN и системные операции на целевом оборудовании.

## Как из этого репозитория получается Setup

Перед валидацией workflow запускает `tools/refresh_license_integrity.py`: он генерирует SHA-256 fingerprints байткода лицензии на том же Python 3.12, который используется для Windows-сборки. Это предотвращает ложные ошибки из-за различий байткода между версиями Python.

При Push тега `v2.2.4` (и последующих `v*`) GitHub Actions выполняет такую цепочку:

1. Проверяет `miloneg_visuals.pyw`, `assets`, шрифты и шаблон Inno Setup.
2. Собирает `milonegvisuals.exe` через PyInstaller в режиме `onedir`.
3. Проверяет `dist/milonegvisuals/milonegvisuals.exe` и шрифты в `_internal/assets/fonts`.
4. Упаковывает содержимое `dist/milonegvisuals` в `MILONEG_VISUALS_2.2.4.zip` с EXE в корне архива.
5. Проверяет структуру ZIP и SHA-256.
6. Компилирует онлайн-установщик `milonegvisuals_Setup.exe`; в Inno Setup включён `ArchiveExtraction=full` для ZIP.
7. Публикует оба файла в GitHub Release.

Этот исходный ZIP предназначен для замены файлов репозитория. Его не нужно вручную прикреплять к Release как готовый установочный пакет. Setup и payload ZIP создаются workflow автоматически.
