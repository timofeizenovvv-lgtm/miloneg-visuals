# MILONEG VISUALS 2.11.2 — отчёт проверок

## Выполнено локально в среде разработки
- `python -m py_compile miloneg_visuals.pyw process_affinity.py tests/test_process_affinity.py tools/validate_project.py tools/windows_affinity_smoke.py tools/windows_gui_smoke.py` — успешно.
- `python tools/validate_project.py 2.11.2` — успешно: версия, 12 страниц, навигация аккаунта/процессов, ресурсы, шрифты, тестовые скрипты, Setup и workflow согласованы.
- `python -m unittest discover -s tests -v` — 14 тестов прошли.
- YAML-разбор `.github/workflows/build-release.yml` — успешно.
- Проверка Setup-шаблона: `ArchiveExtraction=full`, имя `milonegvisuals.exe`, URL и SHA-256 placeholders — успешно.
- Структура проекта и наличие ресурсов проверены.

## Что не удалось выполнить в этой среде
Эта среда работает на Linux, не имеет PySide6 и не предоставляет Windows API. Поэтому:
- `tools/windows_affinity_smoke.py` пропущен: реальный `OpenProcess / SetProcessAffinityMask / GetProcessAffinityMask` требует Windows.
- `tools/windows_gui_smoke.py` пропущен: создание настоящих PySide6-страниц и тест Windows-диалогов должны выполняться на Windows.
- Нативную сборку PyInstaller и компиляцию Inno Setup локально не выполняли.

## Обязательный gate перед публикацией
GitHub Actions на `windows-latest` настроен выполнить unit tests, реальный affinity smoke test, Qt offscreen smoke test, PyInstaller, проверку структуры ZIP и Inno Setup. Если любой шаг не пройдёт, workflow завершится ошибкой и не опубликует готовые Setup/ZIP. Использовать установщик следует только после зелёной галочки Actions.

## Техническое ограничение GAMESET
GAMESET реально ограничивает набор логических процессоров только для выбранного игрового процесса через process affinity mask. Hyper-Threading / SMT-only выбирает дополнительные логические потоки. Физически обесточить ядра процессора отдельно для одной игры через обычный Windows user-mode API невозможно; это приложение не меняет BIOS/UEFI и питание ядер.
