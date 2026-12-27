# Исправление структуры сборки 2.10.9

Причина предыдущей ошибки: PyInstaller 6 в режиме `--onedir` хранит вспомогательные файлы в `_internal`, а workflow проверял старую структуру без этой папки. Шрифты были в исходном репозитории; проверялся неправильный путь после сборки.

В 2.10.9 workflow явно задаёт `--contents-directory _internal` и проверяет: 
- `dist/milonegvisuals/milonegvisuals.exe`
- `dist/milonegvisuals/_internal/assets/fonts/Comfortaa-Regular.ttf`
- `dist/milonegvisuals/_internal/assets/fonts/Comfortaa-Bold.ttf`
- `dist/milonegvisuals/_internal/assets/miloneg_star.ico`

Release ZIP сохраняет эту же структуру. Setup распаковывает архив в `{app}`, EXE остаётся в корне установки, ресурсы — в `{app}\_internal\assets`. Ярлыки используют иконку из `_internal`.

Файл `miloneg_visuals.pyw` взят из основного проекта пользователя; кроме строки версии `APP_VERSION`, его содержимое не менялось относительно версии 2.10.7.


В версии 2.10.9 изменена только подпись группы бокового меню на «ОПТИМИЗАЦИЯ» и визуальный порядок системных пунктов. Индексы страниц и связи обработчиков сохранены.
