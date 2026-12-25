# MILONEG VISUALS 2.0 — пошагово через GitHub Desktop

## Что скачивают обычные пользователи

Пользователю отдавай только `MILONEG_VISUALS_Setup.exe` из раздела Releases.

Setup сам скачивает `MILONEG_VISUALS_2.0.zip` из того же GitHub Release, сверяет SHA-256 и распаковывает приложение. ZIP содержит не исходники и не инструменты разработчика, а `MILONEG VISUALS.exe` плюс обязательные DLL, Qt-плагины и другие runtime-файлы PyInstaller. Это onedir-сборка: один EXE без соседних файлов не является полным приложением.

В пользовательский релиз НЕ попадают `.pyw`, исходники, GitHub Actions, BAT для сборки или личный Key Manager.

## Что сделать после установки GitHub Desktop

1. Открой GitHub Desktop и войди в аккаунт GitHub.
2. В меню выбери `File → Clone repository…`.
3. Открой вкладку `GitHub.com`, найди свой репозиторий `miloneg-visuals` и нажми `Clone`.
4. Когда репозиторий откроется, нажми `Repository → Show in Explorer`.
5. Скачай и распакуй архив проекта, который я передал. Открой его внутреннюю папку `MILONEG_VISUALS_2.0_GITHUB_PROJECT`.
6. Скопируй ВСЁ её содержимое в папку репозитория, открытую на шаге 4. Согласись на слияние папки `.github`, если Windows спросит. Не создавай дополнительную вложенную папку вокруг файлов: `miloneg_visuals.pyw` должен лежать прямо в корне репозитория, а workflow — в `.github/workflows/build-release.yml`.
7. Вернись в GitHub Desktop. Внизу слева в `Summary` напиши `Add MILONEG VISUALS 2.0 build`.
8. Нажми `Commit to main`, затем `Push origin`.
9. На сайте GitHub открой свой репозиторий → `Actions`. Убедись, что вкладка Actions включена. Сборка пока не запустится — она запускается тегом релиза.
10. Открой `Releases` → `Draft a new release`.
11. В `Choose a tag` введи `v2.0`, выбери `Create new tag: v2.0 on publish`, а в `Target` выбери `main`.
12. В `Release title` напиши `MILONEG VISUALS 2.0` и нажми `Publish release`.
13. Открой `Actions` и дождись завершения `Build MILONEG VISUALS 2.0 release`. Если появится красный крестик, открой запуск, нажми на шаг с ошибкой и пришли мне текст ошибки.
14. После зелёной сборки зайди в `Releases` → `MILONEG VISUALS 2.0` → `Assets`. Там появятся `MILONEG_VISUALS_Setup.exe` и внутренний `MILONEG_VISUALS_2.0.zip`.

## Что отдавать клиентам

Отправляй только `MILONEG_VISUALS_Setup.exe`. Не отправляй GitHub-архив исходного проекта и не проси пользователя скачивать ZIP с runtime-файлами вручную. Setup загружает ZIP автоматически.

## Если GitHub Actions выключен

В репозитории открой `Settings → Actions → General` и разреши выполнение Actions. В `Workflow permissions` можно оставить `Read repository contents permission`, потому что workflow явно задаёт `permissions: contents: write` на уровне файла.

## Важные замечания

- Сборка рассчитана на Windows 10/11 x64. Пользователю не нужен Python.
- В репозиторий не добавляй личный генератор ключей, приватный RSA-ключ, лицензии клиентов или секреты.
- Setup устанавливается в `%LOCALAPPDATA%\\Programs\\MILONEG VISUALS`, не требует прав администратора для установки.
- Сборка `--onedir` включает EXE и его runtime-библиотеки. Setup скачивает ZIP со всем комплектом, а не только один EXE.
- Возможности OCR могут требовать отдельной установки Tesseract OCR. Системные функции могут требовать повышенных прав.
- Setup не имеет Authenticode-подписи сертификатом издателя; Windows SmartScreen может предупредить о неизвестном издателе.
