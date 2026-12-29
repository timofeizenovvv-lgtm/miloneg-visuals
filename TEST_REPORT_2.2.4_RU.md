# MILONEG VISUALS 2.2.4 — отчёт проверок

Проверено в доступной Linux-среде:

- `python tools/refresh_license_integrity.py` — успешно; создано 21 fingerprint для активного интерпретатора.
- Повторный запуск fingerprint refresher — успешно.
- `python tools/validate_project.py 2.2.4` — успешно.
- `python -m unittest discover -s tests -v` — 14 тестов успешно.
- `python -m py_compile ...` — успешно для основного приложения, affinity-модулей и CI-скриптов.
- ZIP integrity — проверяется после упаковки.

Ограничение проверки: локальная среда не Windows. Полные Qt offscreen smoke, реальный Windows CPU-affinity smoke, PyInstaller и Inno Setup должны быть подтверждены запуском GitHub Actions на `windows-latest` с Python 3.12. Workflow обновлён так, чтобы сначала генерировать fingerprints именно Python 3.12 runner, а затем выполнять валидацию и сборку.
