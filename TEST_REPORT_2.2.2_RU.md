# MILONEG VISUALS 2.2.2 — отчёт проверок
- Проверено статическим валидатором: кнопка добавления EXE присутствует в отдельной строке действий и подключена к обработчику выбора файла.

Проверки, которые выполняются при подготовке исходного архива:
- `python tools/validate_project.py 2.2.2` — проверка версии, 12 страниц, навигации, GAMESET, ресурсов, шрифтов, Setup и workflow.
- `python -m unittest discover -s tests -v` — unit-тесты process affinity.
- `python -m py_compile miloneg_visuals.pyw process_affinity.py fix_affinity.py tools/validate_project.py tools/windows_gui_smoke.py tools/windows_affinity_smoke.py` — синтаксическая компиляция Python-файлов.
- `tools/windows_gui_smoke.py` — Windows-only GUI проверка, выполняемая GitHub Actions; USB-задача изолирована от общей очереди.
- `tools/windows_affinity_smoke.py` — Windows-only проверка применения и отката affinity.

Важно: отчёт не утверждает, что Windows smoke tests уже пройдены. Релиз считается готовым только после зелёного GitHub Actions на Windows runner и появления `milonegvisuals_Setup.exe` в Release assets.
