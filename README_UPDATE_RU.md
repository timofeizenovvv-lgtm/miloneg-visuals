# MILONEG VISUALS 2.10.6 — исправление онлайн-установщика

## Исправление Setup
- Причина: Setup пытался распаковать ZIP с режимом `ArchiveExtraction=enhanced/nopassword`. Этот режим Inno Setup поддерживает только `.7z`, поэтому ZIP завершался ошибкой `The archive format is unsupported`.
- Исправлено на `ArchiveExtraction=full`, который поддерживает ZIP.
- Workflow проверяет целостность ZIP и наличие `milonegvisuals.exe` непосредственно в корне архива до публикации Setup.
- Версия Setup и VersionInfo согласованы с тегом 2.10.6.
- Второе сообщение `CreateProcess failed; code 2` было следствием первого: приложение не распаковалось, поэтому EXE отсутствовал. При успешной распаковке Setup запускает `{app}\milonegvisuals.exe`.

## Загрузка обновления в GitHub
1. Сделай резервную копию папки репозитория.
2. Распакуй архив и открой `miloneg_v210`.
3. Скопируй содержимое в корень существующего репозитория `miloneg-visuals`, соглашаясь на замену.
4. Не удаляй `.git`.
5. В GitHub Desktop сделай Commit: `MILONEG VISUALS 2.10.6 — fix ZIP extraction in Setup`.
6. Нажми **Push origin**.
7. В GitHub создай новый Release с новым тегом `v2.10.6`, Target `main`, Title `MILONEG VISUALS 2.10.6`.
8. Открой **Actions** и дождись успешной сборки. В Releases должны появиться `MILONEG_VISUALS_2.10.6.zip` и `milonegvisuals_Setup.exe`.
9. Скачивай Setup именно из Release `v2.10.6`; старый Setup `v2.10.5` содержит неправильный режим распаковки.

## Что проверить после сборки
- ZIP в Release должен содержать `milonegvisuals.exe` в корне, а не внутри дополнительной вложенной папки.
- Setup скачивает этот ZIP с проверкой SHA-256 и распаковывает его в `{app}`.
- После установки ярлык и финальный запуск указывают на `{app}\milonegvisuals.exe`.

Проверки исходников и структуры ZIP выполнены в текущей среде. Полную установку на Windows и запуск приложения здесь выполнить нельзя; после публикации проверь Setup на тестовом ПК.
