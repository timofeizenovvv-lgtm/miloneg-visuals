# MILONEG VISUALS 2.2.3 — отчёт проверок

Проверки исходников и структуры выполняются валидатором, unit-тестами и компиляцией Python. Добавлены статические проверки наличия anti-tamper guard в `main`, `on_tab` и `_periodic_license_check`.

GitHub Actions на Windows должен отдельно подтвердить GUI smoke, Windows process-affinity smoke, PyInstaller и Inno Setup. До успешного Windows workflow установщик не считается проверенным.

Anti-tamper SHA-256 — дополнительное обнаружение простых изменений байткода/публичной конфигурации, не гарантия невозможности модификации приложения.
