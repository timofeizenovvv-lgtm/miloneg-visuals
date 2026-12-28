# Структура сборки MILONEG VISUALS 2.11.2

## Основные файлы
- `miloneg_visuals.pyw` — основное приложение, основанное на последнем пользовательском `miloneg_visuals (9).pyw`, дополненное отдельной вкладкой «Процессы», выбором файла ROB RUN и фоновым сканированием USB.
- `process_affinity.py` — Windows CPU Sets / process affinity API и чистые функции топологии, выбора HT/SMT и точного сопоставления EXE по полному пути.
- `assets/` — звезда, корона, ICO и Comfortaa Regular/Bold.
- `tests/test_process_affinity.py` — unit-тесты разбора топологии и выбора потоков.
- `tools/windows_affinity_smoke.py` — Windows integration smoke test: тестовый дочерний процесс, установка и проверка affinity, восстановление исходной маски.
- `tools/windows_gui_smoke.py` — Qt offscreen smoke test: создание 12 страниц, лицензионный переход, выбор EXE, HT/SMT, выбор settings-файла и неблокирующее сканирование USB.
- `tools/validate_project.py` — статические release-проверки.
- `.github/workflows/build-release.yml` — тесты, PyInstaller onedir, ZIP и Inno Setup.
- `Setup_MILONEG_VISUALS.iss.template` — загрузчик ZIP с SHA-256 и `ArchiveExtraction=full`.

## Важное ограничение Windows
Вкладка «Процессы» не выключает физическое питание ядер и не меняет BIOS. Она задаёт реальное ограничение логических процессоров для конкретного игрового процесса через process affinity mask, а при наличии API дополнительно назначает Windows CPU Sets. После установки маска считывается обратно и сверяется. Hyper-Threading / SMT выбор означает выбор вторых логических потоков каждого физического ядра. Для процесса, который использует несколько processor groups одновременно, функция fail-closed: она отказывается применять профиль, так как CPU Sets по умолчанию не эквивалентны жёсткой маске для всех уже работающих потоков.

## Проверки
Локальные unit/static checks запускаются командами:
```powershell
python -m py_compile miloneg_visuals.pyw process_affinity.py
python -m unittest discover -s tests -v
python tools/validate_project.py 2.11.2
```
Настоящие Windows API и GUI smoke tests выполняются только в Windows GitHub Runner командами `python tools/windows_affinity_smoke.py` и `python tools/windows_gui_smoke.py`. GUI smoke создаёт все страницы в offscreen Qt, проверяет выбор ROB RUN settings-файла и время возврата из USB discovery. Release workflow не опубликует Setup, если unit-тесты, affinity smoke, GUI smoke, сборка или проверка ZIP не пройдут.

После релиза всё равно вручную проверьте на целевом ПК: прицел поверх игры, F7–F11, звук/WASAPI и системные действия, потому что CI не заменяет тест на каждом драйвере и оборудовании.
