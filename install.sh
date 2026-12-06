#!/bin/bash

# «Гимнаст» — скрипт установки и управления
# Запуск: bash <(curl -sL https://raw.githubusercontent.com/plushkinv/gimnast/main/install.sh)
# 
# === АВТОМАТИЧЕСКИЙ ЗАПУСК (БЕЗ ДИАЛОГОВ) ===
#
# 1. Запуск прямо с GitHub (для чистой установки или если папки ещё нет):
# bash <(curl -sL https://raw.githubusercontent.com/plushkinv/gimnast/main/install.sh) install <BOT_TOKEN> <ADMIN_ID>
# bash <(curl -sL https://raw.githubusercontent.com/plushkinv/gimnast/main/install.sh) update [COMMIT_OR_BRANCH]
# bash <(curl -sL https://raw.githubusercontent.com/plushkinv/gimnast/main/install.sh) reset [COMMIT_OR_BRANCH]
# bash <(curl -sL https://raw.githubusercontent.com/plushkinv/gimnast/main/install.sh) rollback SNAPSHOT_ID
# bash <(curl -sL https://raw.githubusercontent.com/plushkinv/gimnast/main/install.sh) status
#
# 2. Локальный запуск (если репозиторий уже установлен и нужно просто обновить/сбросить):
# bash install.sh update [COMMIT_OR_BRANCH]
# bash install.sh reset [COMMIT_OR_BRANCH]
# bash install.sh rollback SNAPSHOT_ID
# bash install.sh status

set -e

INSTALL_DIR="/root/gimnast"
REPO_URL="https://github.com/plushkinv/gimnast.git"
VENV_DIR="$INSTALL_DIR/venv"
SERVICE_FILE="gimnast.service"
WORKER_SERVICE_FILE="gimnast-worker.service"
UPDATER_SERVICE_FILE="gimnast-updater@.service"
DB_PATH="$INSTALL_DIR/database/gimnast.db"
INSTALL_LANGUAGE=ru
LANGUAGE_EXPLICIT=0

select_language() {
    local selected=0 key sequence answer
    if [ ! -t 0 ] || [ ! -t 1 ]; then
        printf '1) %s\n2) %s\n' "$(installer_text installer.language.ru)" "$(installer_text installer.language.en)"
        read -r -p "$(installer_text installer.language.numbered)" answer || return 1
        case "$answer" in
            ''|1) INSTALL_LANGUAGE=ru ;;
            2) INSTALL_LANGUAGE=en ;;
            *) return 1 ;;
        esac
        return
    fi
    if [ "${TERM:-dumb}" = dumb ]; then
        printf '1) %s\n2) %s\n' "$(installer_text installer.language.ru)" "$(installer_text installer.language.en)"
        while true; do
            read -r -p "$(installer_text installer.language.numbered)" answer || return 1
            case "$answer" in ''|1) INSTALL_LANGUAGE=ru; return;; 2) INSTALL_LANGUAGE=en; return;; q|Q) return 1;; esac
        done
    fi
    printf '%s\n\n\n' "$(installer_text installer.language.arrows)"
    while true; do
        printf '\033[2A\r\033[K%s %s\n\r\033[K%s %s\n' \
            "$([ "$selected" = 0 ] && printf '>' || printf ' ')" "$(installer_text installer.language.ru)" \
            "$([ "$selected" = 1 ] && printf '>' || printf ' ')" "$(installer_text installer.language.en)"
        IFS= read -rsn1 key || return 1
        case "$key" in
            '') break ;;
            q|Q) return 1 ;;
            $'\033')
                # This timeout decodes Escape only; the selection never expires.
                IFS= read -rsn2 -t 0.2 sequence || return 1
                case "$sequence" in '[A'|'[B') selected=$((1-selected));; esac ;;
        esac
    done
    if [ "$selected" = 0 ]; then INSTALL_LANGUAGE=ru; else INSTALL_LANGUAGE=en; fi
}

installed_language() {
    [ -f "$DB_PATH" ] || return 0
    local python_bin="$VENV_DIR/bin/python"
    if [ ! -x "$python_bin" ]; then python_bin=$(command -v python3) || return 1; fi
    "$python_bin" - "$DB_PATH" <<'PY'
import sqlite3, sys
from pathlib import Path
with sqlite3.connect(Path(sys.argv[1]).as_uri() + '?mode=ro', uri=True) as db:
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='settings'").fetchone():
        row = db.execute("SELECT value FROM settings WHERE key='default_locale'").fetchone()
        print(row[0] if row else 'ru')
PY
}

validate_language() {
    local saved
    saved=$(installed_language) || return 1
    if [ -n "$saved" ]; then
        if [ "$LANGUAGE_EXPLICIT" = 1 ] && [ "$INSTALL_LANGUAGE" != "$saved" ]; then
            print_err "$(INSTALL_LANGUAGE="$saved" installer_text installer.language.conflict)"
            return 1
        fi
        INSTALL_LANGUAGE="$saved"
    fi
}

# Цвета для вывода
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
CYAN='\033[0;36m'
NC='\033[0m'

# BEGIN GENERATED INSTALLER CATALOG
installer_text() {
    local key="$1"; shift
    case "${INSTALL_LANGUAGE%%-*}:$key" in
        ru:installer.20bcafd4a40c) printf 'Python из виртуального окружения не найден: %s' "${1}" ;;
        ru:installer.c7a2aedd7acc) printf 'Не удалось создать и проверить backup базы данных. Перезапись отменена.'  ;;
        ru:installer.388277bf165a) printf 'Исполнитель backup не вернул идентификатор точки отката'  ;;
        ru:installer.77e9f13738de) printf 'Создан pre-update backup: %s' "${1}" ;;
        ru:installer.f41a6d07a2ca) printf 'Не найден исполнитель созданной точки отката'  ;;
        ru:installer.2c69cb1099a8) printf 'Точка ручного отката привязана к установленному коммиту'  ;;
        ru:installer.15727799a763) printf 'Команда flock не найдена; безопасная перезапись невозможна'  ;;
        ru:installer.3a4cf8f71347) printf 'Уже выполняется другое обновление или откат'  ;;
        ru:installer.96a2768e0314) printf 'Настройка конфигурации'  ;;
        ru:installer.e0a9a9d08cc3) printf 'Автоматический режим: используем переданные параметры'  ;;
        ru:installer.97fa2d2f69d0) printf '%sОбнаружен существующий config.py%s' "${1}" "${2}" ;;
        ru:installer.9b74306835da) printf 'Использовать существующие настройки? (Y/n): '  ;;
        ru:installer.b6a043e1a1ca) printf 'Используем существующий config.py'  ;;
        ru:installer.1a95823abd2f) printf '%sВведите данные для настройки бота:%s' "${1}" "${2}" ;;
        ru:installer.720b31121b66) printf 'BOT_TOKEN (от @BotFather): '  ;;
        ru:installer.1ca36a5300cf) printf 'BOT_TOKEN не может быть пустым!'  ;;
        ru:installer.8ba20d85ea71) printf 'ADMIN_IDS (Telegram ID первоначального владельца): '  ;;
        ru:installer.f8cedc0d40b5) printf 'Telegram ID первоначального владельца должен быть числом!'  ;;
        ru:installer.003896a96c5a) printf 'Данные получены'  ;;
        ru:installer.ce6e4b064b00) printf 'config.py создан с вашими настройками'  ;;
        ru:installer.e025eabafa3a) printf 'Установка системных зависимостей'  ;;
        ru:installer.af91363edbb3) printf 'Системные пакеты обновлены'  ;;
        ru:installer.1a10695c9f9f) printf 'python3-venv, python3-pip, git установлены'  ;;
        ru:installer.63f90013db32) printf 'Настройка виртуального окружения Python'  ;;
        ru:installer.a4c00cab4883) printf 'Виртуальное окружение создано: %s' "${1}" ;;
        ru:installer.0e728c0753ab) printf 'Зависимости Python установлены в venv'  ;;
        ru:installer.bb87b2c0b05e) printf 'Настройка автозапуска (systemd)'  ;;
        ru:installer.fb72cc70d78f) printf 'Не удалось записать основной systemd-сервис'  ;;
        ru:installer.32527f769ebb) printf 'Не удалось записать systemd-сервис worker'  ;;
        ru:installer.c89058946ada) printf 'Не удалось записать постоянный updater-service'  ;;
        ru:installer.f291e42635e0) printf 'Не удалось зарегистрировать постоянный updater-service'  ;;
        ru:installer.d427c9d41892) printf 'Не удалось включить автозапуск основного сервиса и worker'  ;;
        ru:installer.b0c9892426ab) printf 'Не удалось запустить worker рядом с уже работающим ботом'  ;;
        ru:installer.650fd1daeef9) printf 'Systemd-сервисы бота и worker установлены и включены в автозапуск'  ;;
        ru:installer.6db7fcaed4df) printf 'Постоянный updater-service зарегистрирован'  ;;
        ru:installer.6a6491c0087c) printf 'Бот и worker запущены и работают!'  ;;
        ru:installer.a30af262e485) printf 'Бот или worker не запустился. Проверьте логи:'  ;;
        ru:installer.e1a03930e0b8) printf '🚀 Установка проекта «Гимнаст»'  ;;
        ru:installer.df667b1033d5) printf '«Гимнаст» уже установлен в %s' "${1}" ;;
        ru:installer.8c71209d8aae) printf 'Автоматический режим: принудительная переустановка'  ;;
        ru:installer.c44cc29499c0) printf '  1) Безопасно переустановить на месте'  ;;
        ru:installer.5a77abb145ad) printf '  2) Отмена'  ;;
        ru:installer.76a00abc0241) printf 'Выберите [1-2]: '  ;;
        ru:installer.53b9d48aa1e8) printf 'Установка отменена.'  ;;
        ru:installer.2cbcc2687734) printf 'Переустановка не завершена; при необходимости выполните ручной откат'  ;;
        ru:installer.48727aa820c5) printf '✅ Переустановка завершена!'  ;;
        ru:installer.117d56129e16) printf '  Директория: %s%s%s' "${1}" "${2}" "${3}" ;;
        ru:installer.040db7c5bd1f) printf '  Все копии БД сохранены в: %s%s/backup%s' "${1}" "${2}" "${3}" ;;
        ru:installer.0a1abbd0550c) printf 'Загрузка проекта «Гимнаст»'  ;;
        ru:installer.c360d3ff9037) printf 'Репозиторий клонирован'  ;;
        ru:installer.82a0a5567ea8) printf 'Запуск бота'  ;;
        ru:installer.9d95ad86a63f) printf '✅ Установка завершена!'  ;;
        ru:installer.7247c431dc66) printf '  Виртуальное окружение: %s%s%s' "${1}" "${2}" "${3}" ;;
        ru:installer.e44cf4d7d18f) printf '  Управление сервисом:'  ;;
        ru:installer.743299ca4453) printf '    %ssystemctl status gimnast%s   — статус' "${1}" "${2}" ;;
        ru:installer.30f47371d988) printf '    %ssystemctl status gimnast-worker%s — статус worker' "${1}" "${2}" ;;
        ru:installer.c918f4b07097) printf '    %ssystemctl restart gimnast%s  — перезапуск' "${1}" "${2}" ;;
        ru:installer.9ffe745acdc4) printf '    %ssystemctl stop gimnast%s     — остановка' "${1}" "${2}" ;;
        ru:installer.358108ea3037) printf '    %sjournalctl -u gimnast -f%s   — логи' "${1}" "${2}" ;;
        ru:installer.20dfdecacae8) printf '🔄 Мягкое обновление'  ;;
        ru:installer.35f55e284076) printf '«Гимнаст» не установлен в %s' "${1}" ;;
        ru:installer.a265cab956e4) printf 'Не удалось подготовить systemd-сервисы перед обновлением'  ;;
        ru:installer.57504dc864a9) printf 'Не удалось получить список обновлений с GitHub'  ;;
        ru:installer.c9340f3d1a57) printf 'Целевая версия обновления недоступна: %s' "${1}" ;;
        ru:installer.7a13d9e19cf6) printf 'Сначала будет установлена обязательная переходная версия %s' "${1}" ;;
        ru:installer.b2f5f795e060) printf 'Не удалось остановить worker перед обновлением'  ;;
        ru:installer.d3972dfde498) printf 'Обновление не установлено'  ;;
        ru:installer.c061dc700faa) printf '⚠️  Жёсткая перезапись'  ;;
        ru:installer.a568332c954c) printf '%sВнимание! Все локальные изменения в коде будут перезаписаны.%s' "${1}" "${2}" ;;
        ru:installer.69512798acc8) printf '%sconfig.py, данные бота и каталог backup/ будут сохранены.%s' "${1}" "${2}" ;;
        ru:installer.f1fb835bae3f) printf 'Продолжить? (y/N): '  ;;
        ru:installer.f549848268cd) printf 'Отменено.'  ;;
        ru:installer.cc0b7e8b2663) printf 'Не удалось загрузить целевую версию с GitHub'  ;;
        ru:installer.81bd93b19c7c) printf 'Целевая версия недоступна: %s' "${1}" ;;
        ru:installer.298504248e01) printf 'Целевая версия нарушает сохранность локальных данных. Перезапись отменена.'  ;;
        ru:installer.04e7570b296b) printf 'Не удалось остановить бот перед перезаписью'  ;;
        ru:installer.4369a8544312) printf 'Не удалось перезаписать Git-версию'  ;;
        ru:installer.4a9d82c855e3) printf 'Код перезаписан, но точку ручного отката не удалось завершить'  ;;
        ru:installer.06d8b5506886) printf 'Не удалось очистить файлы прежней версии'  ;;
        ru:installer.64f02931dc63) printf 'Код перезаписан (%s)' "${1}" ;;
        ru:installer.58b38017d022) printf 'Не удалось обновить зависимости. Выполните ручной откат.'  ;;
        ru:installer.f0e985ff34a4) printf 'Зависимости обновлены'  ;;
        ru:installer.4536f2abc906) printf 'Готовые веб-сборки не прошли проверку. Выполните ручной откат.'  ;;
        ru:installer.a017e096b695) printf 'Не удалось обновить systemd-сервисы. Выполните ручной откат.'  ;;
        ru:installer.f4a487a60fd7) printf 'Бот не запустился после перезаписи. Выполните ручной откат.'  ;;
        ru:installer.d16c40617896) printf 'Бот и worker перезаписаны и запущены'  ;;
        ru:installer.e641fe40ee22) printf 'Бот не работает после перезаписи. Выполните ручной откат.'  ;;
        ru:installer.6c57830b1f7e) printf '↩️ Откат обновления'  ;;
        ru:installer.5b6607f572ea) printf 'Не найден Python для автономного отката'  ;;
        ru:installer.8cb9fb3836e2) printf 'В backup/pre_update не найден автономный исполнитель отката'  ;;
        ru:installer.7fbacdf608cd) printf '🩺 Диагностика «Гимнаст»'  ;;
        ru:installer.9f4ff84b01e8) printf 'Не удалось определить Git HEAD'  ;;
        ru:installer.9bac362de73a) printf 'Рабочее дерево содержит Git-visible изменения (individual build)'  ;;
        ru:installer.2b23ad78c4ad) printf 'Рабочее дерево: clean'  ;;
        ru:installer.d615d65d02db) printf 'Python venv не найден: %s' "${1}" ;;
        ru:installer.2486315990e7) printf 'SQLite: проверка целостности не пройдена'  ;;
        ru:installer.68650f047df4) printf 'Логи:'  ;;
        ru:installer.796ef362ac46) printf 'Сначала установите приложение в %s' "${1}" ;;
        ru:installer.34e0f5d610da) printf '1) Отдельный домен, Nginx и сертификат на этом сервере'  ;;
        ru:installer.74e6c527d6ee) printf '2) Уже настроенный внешний HTTPS-прокси'  ;;
        ru:installer.47837a70b961) printf 'Выберите режим [1-2]: '  ;;
        ru:installer.3ecd213893bb) printf 'Домен: '  ;;
        ru:installer.fefc9f84a6ae) printf 'Email сертификата: '  ;;
        ru:installer.ee1db2c1c8bb) printf '   Сертификат выпускается и продлевается автоматически. Условия Let'"'"'s Encrypt — https://letsencrypt.org/repository/'  ;;
        ru:installer.259fce048c6c) printf 'Готовый HTTPS origin (https://domain): '  ;;
        ru:installer.f94626b19379) printf 'Закрытый адрес upstream (например 127.0.0.1): '  ;;
        ru:installer.bd297a3d342d) printf 'Порт upstream: '  ;;
        ru:installer.e28878e61012) printf 'Доверенный адрес/сеть прокси (например 127.0.0.1/32): '  ;;
        ru:installer.149d45ad7e13) printf 'Режим не выбран'  ;;
        ru:installer.479fe7e12799) printf 'Сначала установите приложение'  ;;
        ru:installer.0f452c87e692) printf '  ║          Гимнаст Manager             ║'  ;;
        ru:installer.57f7a4098e8b) printf '  1) 🚀 Установка'  ;;
        ru:installer.b0112870cc55) printf '  2) 🔄 Мягкое обновление (git pull)'  ;;
        ru:installer.abf892f267d3) printf '  3) ⚠️  Жёсткая перезапись (с GitHub)'  ;;
        ru:installer.008385605a99) printf '  4) ↩️  Откат обновления'  ;;
        ru:installer.daa9554c3e10) printf '  5) 🩺 Диагностика'  ;;
        ru:installer.4d0f3437848f) printf '  6) 🌐 Подключить сайт или Mini App с Кастомизатором (web-setup)'  ;;
        ru:installer.73efa24c3ada) printf '  7) 🛠 Восстановить инструменты сборки Кастомизатора (web-tools-setup)'  ;;
        ru:installer.7ee903682e2e) printf '  0) Выход'  ;;
        ru:installer.9f9a67a50de8) printf '  Выберите действие [0-7]: '  ;;
        ru:installer.19000bc8b3a5) printf 'Пока! 👋'  ;;
        ru:installer.eeb648a3817d) printf 'Неверный выбор'  ;;
        ru:installer.45fd859e3ecd) printf 'Скрипт должен быть запущен от root (sudo)'  ;;
        ru:installer.1ddfdd2a8e98) printf 'Для автоматической установки требуются BOT_TOKEN и ADMIN_ID'  ;;
        ru:installer.406751ad2e2b) printf 'Использование: bash install.sh install <BOT_TOKEN> <ADMIN_ID>'  ;;
        ru:installer.efdca846672c) printf 'Неизвестное действие: %s. Доступно: install, update, reset, rollback, status, web-setup, web-tools-setup, web-recover' "${1}" ;;
        ru:installer.language.ru) printf 'Русский'  ;;
        ru:installer.language.en) printf English  ;;
        ru:installer.language.numbered) printf 'Язык / Language [1-2, Enter=1, q=cancel]: '  ;;
        ru:installer.language.arrows) printf 'Язык / Language — ↑ ↓, Enter; q / Esc: cancel'  ;;
        ru:installer.language.conflict) printf 'Язык существующей установки меняется через кастомизатор.'  ;;
        ru:installer.language.invalid) printf 'Некорректный --language: ru или en. / Invalid --language: use ru or en.'  ;;
        ru:installer.usage.install) printf 'Использование / Usage: install BOT_TOKEN ADMIN_ID [--language ru|en]'  ;;
        ru:installer.usage.rollback) printf 'Использование / Usage: rollback SNAPSHOT_ID'  ;;
        ru:installer.usage.web_setup) printf 'При автоматическом запуске web-setup укажите параметры.'  ;;
        ru:installer.usage.action) printf 'Неизвестное действие / Unknown action'  ;;
        en:installer.20bcafd4a40c) printf 'Python from virtual environment not found: %s' "${1}" ;;
        en:installer.c7a2aedd7acc) printf 'Failed to create and check backup database. Overwrite cancelled.'  ;;
        en:installer.388277bf165a) printf 'The backup executor did not return the rollback point identifier'  ;;
        en:installer.77e9f13738de) printf 'Pre-update backup created: %s' "${1}" ;;
        en:installer.f41a6d07a2ca) printf 'The executor of the created rollback point was not found'  ;;
        en:installer.2c69cb1099a8) printf 'The manual rollback point is tied to the established commit'  ;;
        en:installer.15727799a763) printf 'flock command not found; secure overwrite not possible'  ;;
        en:installer.3a4cf8f71347) printf 'Another update or rollback is already in progress'  ;;
        en:installer.96a2768e0314) printf 'Configuration setup'  ;;
        en:installer.e0a9a9d08cc3) printf 'Automatic mode: use the passed parameters'  ;;
        en:installer.97fa2d2f69d0) printf '%s Existing config.py detected %s' "${1}" "${2}" ;;
        en:installer.9b74306835da) printf 'Use existing settings? (Y/n): '  ;;
        en:installer.b6a043e1a1ca) printf 'Using existing config.py'  ;;
        en:installer.1a95823abd2f) printf '%sEnter data to configure the bot:%s' "${1}" "${2}" ;;
        en:installer.720b31121b66) printf 'BOT_TOKEN (from @BotFather): '  ;;
        en:installer.1ca36a5300cf) printf 'BOT_TOKEN cannot be empty!'  ;;
        en:installer.8ba20d85ea71) printf 'ADMIN_IDS (Telegram ID of original owner): '  ;;
        en:installer.f8cedc0d40b5) printf 'Telegram ID of the original owner must be a number!'  ;;
        en:installer.003896a96c5a) printf 'Data received'  ;;
        en:installer.ce6e4b064b00) printf 'config.py created with your settings'  ;;
        en:installer.e025eabafa3a) printf 'Installing system dependencies'  ;;
        en:installer.af91363edbb3) printf 'System packages updated'  ;;
        en:installer.1a10695c9f9f) printf 'python3-venv, python3-pip, git installed'  ;;
        en:installer.63f90013db32) printf 'Setting up a virtual Python environment'  ;;
        en:installer.a4c00cab4883) printf 'Virtual environment created: %s' "${1}" ;;
        en:installer.0e728c0753ab) printf 'Python dependencies installed in venv'  ;;
        en:installer.bb87b2c0b05e) printf 'Setting up autorun (systemd)'  ;;
        en:installer.fb72cc70d78f) printf 'Failed to write main systemd service'  ;;
        en:installer.32527f769ebb) printf 'Failed to write systemd service worker'  ;;
        en:installer.c89058946ada) printf 'Failed to write permanent updater-service'  ;;
        en:installer.f291e42635e0) printf 'Failed to register persistent updater-service'  ;;
        en:installer.d427c9d41892) printf 'Failed to enable autostart of main service and worker'  ;;
        en:installer.b0c9892426ab) printf 'Could not start a worker next to an already running bot'  ;;
        en:installer.650fd1daeef9) printf 'Systemd bot and worker services are installed and included in autostart'  ;;
        en:installer.6db7fcaed4df) printf 'Permanent updater-service registered'  ;;
        en:installer.6a6491c0087c) printf 'The bot and worker are up and running!'  ;;
        en:installer.a30af262e485) printf 'The bot or worker did not start. Check the logs:'  ;;
        en:installer.e1a03930e0b8) printf '🚀 Installation of the “Gimnast” project'  ;;
        en:installer.df667b1033d5) printf '"Gimnast" is already installed in %s' "${1}" ;;
        en:installer.8c71209d8aae) printf 'Automatic mode: forced reinstallation'  ;;
        en:installer.c44cc29499c0) printf '  1) Safely reinstall on site'  ;;
        en:installer.5a77abb145ad) printf '  2) Cancel'  ;;
        en:installer.76a00abc0241) printf 'Select [1-2]: '  ;;
        en:installer.53b9d48aa1e8) printf 'Installation cancelled.'  ;;
        en:installer.2cbcc2687734) printf 'Reinstallation is not complete; perform a manual rollback if necessary'  ;;
        en:installer.48727aa820c5) printf '✅ Reinstallation complete!'  ;;
        en:installer.117d56129e16) printf '  Directory: %s%s%s' "${1}" "${2}" "${3}" ;;
        en:installer.040db7c5bd1f) printf '  All database copies are saved in: %s%s/backup%s' "${1}" "${2}" "${3}" ;;
        en:installer.0a1abbd0550c) printf 'Downloading the project "Gimnast"'  ;;
        en:installer.c360d3ff9037) printf 'Repository cloned'  ;;
        en:installer.82a0a5567ea8) printf 'Running a bot'  ;;
        en:installer.9d95ad86a63f) printf '✅ Installation complete!'  ;;
        en:installer.7247c431dc66) printf '  Virtual environment: %s%s%s' "${1}" "${2}" "${3}" ;;
        en:installer.e44cf4d7d18f) printf '  Service management:'  ;;
        en:installer.743299ca4453) printf '    %ssystemctl status gimnast%s - status' "${1}" "${2}" ;;
        en:installer.30f47371d988) printf '    %ssystemctl status gimnast-worker%s — worker status' "${1}" "${2}" ;;
        en:installer.c918f4b07097) printf '    %ssystemctl restart gimnast%s - restart' "${1}" "${2}" ;;
        en:installer.9ffe745acdc4) printf '    %ssystemctl stop gimnast%s - stop' "${1}" "${2}" ;;
        en:installer.358108ea3037) printf '    %sjournalctl -u gimnast -f%s - logs' "${1}" "${2}" ;;
        en:installer.20dfdecacae8) printf '🔄 Soft update'  ;;
        en:installer.35f55e284076) printf '"Gimnast" is not installed in %s' "${1}" ;;
        en:installer.a265cab956e4) printf 'Failed to prepare systemd services before upgrade'  ;;
        en:installer.57504dc864a9) printf 'Failed to get list of updates from GitHub'  ;;
        en:installer.c9340f3d1a57) printf 'Update target version not available: %s' "${1}" ;;
        en:installer.7a13d9e19cf6) printf 'The mandatory transition version %s will be installed first' "${1}" ;;
        en:installer.b2f5f795e060) printf 'Failed to stop worker before update'  ;;
        en:installer.d3972dfde498) printf 'Update not installed'  ;;
        en:installer.c061dc700faa) printf '⚠️ Hard rewrite'  ;;
        en:installer.a568332c954c) printf '%sAttention! All local changes to the code will be overwritten.%s' "${1}" "${2}" ;;
        en:installer.69512798acc8) printf '%sconfig.py, bot data and backup/ directory will be saved.%s' "${1}" "${2}" ;;
        en:installer.f1fb835bae3f) printf 'Continue? (y/N): '  ;;
        en:installer.f549848268cd) printf Canceled.  ;;
        en:installer.cc0b7e8b2663) printf 'Failed to download target version from GitHub'  ;;
        en:installer.81bd93b19c7c) printf 'Target version not available: %s' "${1}" ;;
        en:installer.298504248e01) printf 'The target version violates the security of local data. Overwrite cancelled.'  ;;
        en:installer.04e7570b296b) printf 'Failed to stop the bot before rewriting'  ;;
        en:installer.4369a8544312) printf 'Failed to overwrite Git version'  ;;
        en:installer.4a9d82c855e3) printf 'Code rewritten, but manual rollback point failed to complete'  ;;
        en:installer.06d8b5506886) printf 'Failed to clean up legacy files'  ;;
        en:installer.64f02931dc63) printf 'Code rewritten (%s)' "${1}" ;;
        en:installer.58b38017d022) printf 'Failed to update dependencies. Perform a manual rollback.'  ;;
        en:installer.f0e985ff34a4) printf 'Dependencies updated'  ;;
        en:installer.4536f2abc906) printf 'Ready-made web assemblies have not been tested. Perform a manual rollback.'  ;;
        en:installer.a017e096b695) printf 'Failed to update systemd services. Perform a manual rollback.'  ;;
        en:installer.f4a487a60fd7) printf 'The bot did not start after rewriting. Perform a manual rollback.'  ;;
        en:installer.d16c40617896) printf 'Bot and worker rewritten and launched'  ;;
        en:installer.e641fe40ee22) printf 'The bot does not work after rewriting. Perform a manual rollback.'  ;;
        en:installer.6c57830b1f7e) printf '↩️ Rollback update'  ;;
        en:installer.5b6607f572ea) printf 'Python for offline rollback not found'  ;;
        en:installer.8cb9fb3836e2) printf 'Autonomous rollback executor not found in backup/pre_update'  ;;
        en:installer.7fbacdf608cd) printf '🩺 Diagnostics “Gimnast”'  ;;
        en:installer.9f4ff84b01e8) printf 'Failed to determine Git HEAD'  ;;
        en:installer.9bac362de73a) printf 'The working tree contains Git-visible changes (individual build)'  ;;
        en:installer.2b23ad78c4ad) printf 'Working tree: clean'  ;;
        en:installer.d615d65d02db) printf 'Python venv not found: %s' "${1}" ;;
        en:installer.2486315990e7) printf 'SQLite: integrity check failed'  ;;
        en:installer.68650f047df4) printf Logs:  ;;
        en:installer.796ef362ac46) printf 'First install the application in %s' "${1}" ;;
        en:installer.34e0f5d610da) printf '1) Separate domain, Nginx and certificate on this server'  ;;
        en:installer.74e6c527d6ee) printf '2) Already configured external HTTPS proxy'  ;;
        en:installer.47837a70b961) printf 'Select mode [1-2]: '  ;;
        en:installer.3ecd213893bb) printf 'Domain: '  ;;
        en:installer.fefc9f84a6ae) printf 'Certificate email: '  ;;
        en:installer.ee1db2c1c8bb) printf '   The certificate is issued and renewed automatically under the Let'"'"'s Encrypt terms at https://letsencrypt.org/repository/'  ;;
        en:installer.259fce048c6c) printf 'Ready HTTPS origin (https://domain): '  ;;
        en:installer.f94626b19379) printf 'Private upstream address (for example 127.0.0.1): '  ;;
        en:installer.bd297a3d342d) printf 'upstream port: '  ;;
        en:installer.e28878e61012) printf 'Trusted proxy address/network (for example 127.0.0.1/32): '  ;;
        en:installer.149d45ad7e13) printf 'No mode selected'  ;;
        en:installer.479fe7e12799) printf 'Install the app first'  ;;
        en:installer.0f452c87e692) printf '  ║ Gimnast Manager ║'  ;;
        en:installer.57f7a4098e8b) printf '  1) 🚀 Installation'  ;;
        en:installer.b0112870cc55) printf '  2) 🔄 Soft update (git pull)'  ;;
        en:installer.abf892f267d3) printf '  3) ⚠️ Hard rewrite (from GitHub)'  ;;
        en:installer.008385605a99) printf '  4) ↩️ Rollback update'  ;;
        en:installer.daa9554c3e10) printf '  5) 🩺 Diagnostics'  ;;
        en:installer.4d0f3437848f) printf '  6) 🌐 Connect a website or Mini App with the Customizer (web-setup)'  ;;
        en:installer.73efa24c3ada) printf '  7) 🛠 Repair Customizer build tools (web-tools-setup)'  ;;
        en:installer.7ee903682e2e) printf '  0) Exit'  ;;
        en:installer.9f9a67a50de8) printf '  Select action [0-7]: '  ;;
        en:installer.19000bc8b3a5) printf 'Bye! 👋'  ;;
        en:installer.eeb648a3817d) printf 'Wrong choice'  ;;
        en:installer.45fd859e3ecd) printf 'The script must be run as root (sudo)'  ;;
        en:installer.1ddfdd2a8e98) printf 'Automatic installation requires BOT_TOKEN and ADMIN_ID'  ;;
        en:installer.406751ad2e2b) printf 'Usage: bash install.sh install <BOT_TOKEN> <ADMIN_ID>'  ;;
        en:installer.efdca846672c) printf 'Unknown action: %s. Available: install, update, reset, rollback, status, web-setup, web-tools-setup, web-recover' "${1}" ;;
        en:installer.language.ru) printf 'Русский'  ;;
        en:installer.language.en) printf English  ;;
        en:installer.language.numbered) printf 'Language [1-2, Enter=1, q=cancel]: '  ;;
        en:installer.language.arrows) printf 'Language — ↑ ↓, Enter; q / Esc: cancel'  ;;
        en:installer.language.conflict) printf 'Change the existing installation language through the Customizer.'  ;;
        en:installer.language.invalid) printf 'Invalid --language: use ru or en.'  ;;
        en:installer.usage.install) printf 'Usage: install BOT_TOKEN ADMIN_ID [--language ru|en]'  ;;
        en:installer.usage.rollback) printf 'Usage: rollback SNAPSHOT_ID'  ;;
        en:installer.usage.web_setup) printf 'Specify web-setup parameters for unattended operation'  ;;
        en:installer.usage.action) printf 'Unknown action'  ;;
        *) if [ "$INSTALL_LANGUAGE" != ru ]; then INSTALL_LANGUAGE=ru installer_text "$key" "$@"; else return 1; fi ;;
    esac
}
# END GENERATED INSTALLER CATALOG

print_header() {
    echo -e "\n${CYAN}========================================${NC}"
    echo -e "${CYAN}  $1${NC}"
    echo -e "${CYAN}========================================${NC}\n"
}

print_ok() {
    echo -e "${GREEN}[✓]${NC} $1"
}

print_warn() {
    echo -e "${YELLOW}[!]${NC} $1"
}

print_err() {
    echo -e "${RED}[✗]${NC} $1"
}

# Create and verify the mandatory database snapshot before a direct reset.
prepare_update_snapshot() {
    local update_mode="$1"
    local requested_target="$2"
    local python_bin="$VENV_DIR/bin/python"

    if [ ! -x "$python_bin" ]; then
        print_err "$(installer_text installer.20bcafd4a40c "$python_bin")"
        return 1
    fi

    local output
    if ! output=$(
        cd "$INSTALL_DIR" &&
        "$python_bin" -m bot.services.update_rollback prepare \
            --project-root "$INSTALL_DIR" \
            --mode "$update_mode" \
            --requested-target "$requested_target" \
            --actor "installer"
    ); then
        print_err "$(installer_text installer.c7a2aedd7acc)"
        return 1
    fi

    UPDATE_SNAPSHOT_ID=$(echo "$output" | tail -n 1 | tr -d '\r')
    if [ -z "$UPDATE_SNAPSHOT_ID" ]; then
        print_err "$(installer_text installer.388277bf165a)"
        return 1
    fi
    print_ok "$(installer_text installer.77e9f13738de "$UPDATE_SNAPSHOT_ID")"
}

# Bind the direct Git reset to the verified manual rollback point.
mark_update_snapshot_applied() {
    local python_bin="$VENV_DIR/bin/python"
    local runner="$INSTALL_DIR/backup/pre_update/$UPDATE_SNAPSHOT_ID/rollback_runner.py"

    if [ -z "$UPDATE_SNAPSHOT_ID" ] || [ ! -f "$runner" ]; then
        print_err "$(installer_text installer.f41a6d07a2ca)"
        return 1
    fi
    "$python_bin" "$runner" mark-applied \
        --project-root "$INSTALL_DIR" \
        --snapshot-id "$UPDATE_SNAPSHOT_ID" \
        > /dev/null
    print_ok "$(installer_text installer.2c69cb1099a8)"
}

acquire_update_operation_lock() {
    if ! command -v flock > /dev/null 2>&1; then
        print_err "$(installer_text installer.15727799a763)"
        return 1
    fi
    mkdir -p "$INSTALL_DIR/backup/pre_update"
    exec 9> "$INSTALL_DIR/backup/pre_update/.operation.lock"
    if ! flock -n 9; then
        print_err "$(installer_text installer.3a4cf8f71347)"
        exec 9>&-
        return 1
    fi
}

release_update_operation_lock() {
    flock -u 9 2>/dev/null || true
    exec 9>&-
}

# Запрос настроек у пользователя
ask_config() {
    if [ "$AUTO_MODE" != 1 ] && [ -z "$(installed_language)" ]; then
        select_language || return 1
    fi
    print_header "$(installer_text installer.96a2768e0314)"

    if [ "$AUTO_MODE" = "1" ]; then
        NEED_WRITE_CONFIG=1
        print_ok "$(installer_text installer.e0a9a9d08cc3)"
        return 0
    fi

    if [ -f "$INSTALL_DIR/config.py" ]; then
        echo -e "$(installer_text installer.97fa2d2f69d0 "${YELLOW}" "${NC}")"
        read -p "$(installer_text installer.9b74306835da)" use_existing || return 1
        use_existing=${use_existing:-Y}
        if [[ "$use_existing" =~ ^[YyДд]$ ]]; then
            print_ok "$(installer_text installer.b6a043e1a1ca)"
            return 0
        fi
    fi

    echo ""
    echo -e "$(installer_text installer.1a95823abd2f "${CYAN}" "${NC}")"
    echo ""

    while true; do
        read -p "$(installer_text installer.720b31121b66)" bot_token || return 1
        if [[ "$bot_token" =~ ^[0-9]+:[A-Za-z0-9_-]{20,}$ ]]; then
            break
        fi
        print_err "$(installer_text installer.1ca36a5300cf)"
    done

    while true; do
        read -p "$(installer_text installer.8ba20d85ea71)" admin_id || return 1
        if [[ "$admin_id" =~ ^[1-9][0-9]*$ ]]; then
            break
        fi
        print_err "$(installer_text installer.f8cedc0d40b5)"
    done

    BOT_TOKEN="$bot_token"
    ADMIN_ID="$admin_id"
    NEED_WRITE_CONFIG=1
    print_ok "$(installer_text installer.003896a96c5a)"
}

# Создание/обновление config.py
write_config() {
    if [ "$NEED_WRITE_CONFIG" != "1" ]; then
        return 0
    fi

    cp "$INSTALL_DIR/config.py.example" "$INSTALL_DIR/config.py"

    sed -i \
        -e "s|^BOT_TOKEN = .*|BOT_TOKEN = \"$BOT_TOKEN\"|" \
        -e "s|^ADMIN_IDS = .*|ADMIN_IDS = [$ADMIN_ID]|" \
        -e "s|^INSTALLATION_LANGUAGE = .*|INSTALLATION_LANGUAGE = \"$INSTALL_LANGUAGE\"|" \
        "$INSTALL_DIR/config.py"

    print_ok "$(installer_text installer.ce6e4b064b00)"
}

# Установка системных пакетов
install_system_deps() {
    print_header "$(installer_text installer.e025eabafa3a)"

    export DEBIAN_FRONTEND=noninteractive
    export NEEDRESTART_MODE=a

    apt-get update -qq
    apt-get install -y -qq \
        python3-venv \
        python3-pip \
        git \
        > /dev/null 2>&1

    print_ok "$(installer_text installer.af91363edbb3)"
    print_ok "$(installer_text installer.1a10695c9f9f)"
}

# Создание виртуального окружения и установка зависимостей
setup_venv() {
    print_header "$(installer_text installer.63f90013db32)"

    /usr/bin/python3 -m venv "$VENV_DIR"
    print_ok "$(installer_text installer.a4c00cab4883 "$VENV_DIR")"

    "$VENV_DIR/bin/python" -m pip install --upgrade pip -q
    "$VENV_DIR/bin/python" -m pip install --upgrade -r "$INSTALL_DIR/requirements.txt" -q

    print_ok "$(installer_text installer.0e728c0753ab)"
}

# Настройка systemd сервиса
setup_systemd() {
    print_header "$(installer_text installer.bb87b2c0b05e)"

    if ! cat > "/etc/systemd/system/$SERVICE_FILE" << EOF
[Unit]
Description=Гимнаст Telegram Bot
Wants=network-online.target gimnast-worker.service
After=network-online.target
Before=gimnast-worker.service

[Service]
Type=simple
User=root
WorkingDirectory=$INSTALL_DIR
ExecStart=$VENV_DIR/bin/python main.py
Restart=always
RestartSec=5
TimeoutStopSec=45
UMask=0077
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=multi-user.target
EOF
    then
        print_err "$(installer_text installer.fb72cc70d78f)"
        return 1
    fi

    if ! cat > "/etc/systemd/system/$WORKER_SERVICE_FILE" << EOF
[Unit]
Description=Гимнаст Durable Worker
Wants=network-online.target
After=network-online.target gimnast.service
PartOf=gimnast.service

[Service]
Type=simple
User=root
WorkingDirectory=$INSTALL_DIR
ExecStart=$VENV_DIR/bin/python worker.py
Restart=always
RestartSec=5
TimeoutStopSec=45
UMask=0077
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=multi-user.target
EOF
    then
        print_err "$(installer_text installer.32527f769ebb)"
        return 1
    fi
    if ! "$VENV_DIR/bin/python" -m bot.services.update_rollback install-service \
        --project-root "$INSTALL_DIR" \
        --service-name gimnast > /dev/null 2>&1; then
        # A requested intermediate/older commit may not expose install-service
        # yet. Keep the current installer able to provision the stable unit.
        if ! cat > "/etc/systemd/system/$UPDATER_SERVICE_FILE" << EOF
[Unit]
Description=gimnast managed updater for snapshot %i
Wants=network-online.target
After=network-online.target

[Service]
Type=oneshot
User=root
WorkingDirectory=$INSTALL_DIR
ExecStart=$VENV_DIR/bin/python $INSTALL_DIR/backup/pre_update/%i/service_runner.py service-request --project-root $INSTALL_DIR --snapshot-id %i --service-name gimnast
TimeoutStartSec=20min
Restart=on-abnormal
UMask=0077
Environment=PYTHONUNBUFFERED=1
EOF
        then
            print_err "$(installer_text installer.c89058946ada)"
            return 1
        fi
        if ! systemctl daemon-reload; then
            print_err "$(installer_text installer.f291e42635e0)"
            return 1
        fi
    fi
    if ! systemctl enable gimnast gimnast-worker > /dev/null 2>&1; then
        print_err "$(installer_text installer.d427c9d41892)"
        return 1
    fi

    if systemctl is-active --quiet gimnast; then
        if ! systemctl start gimnast-worker; then
            print_err "$(installer_text installer.b0c9892426ab)"
            return 1
        fi
    fi

    print_ok "$(installer_text installer.650fd1daeef9)"
    print_ok "$(installer_text installer.6db7fcaed4df)"
}

# Запуск сервиса
start_service() {
    systemctl start gimnast
    sleep 2

    if systemctl is-active --quiet gimnast && systemctl is-active --quiet gimnast-worker; then
        print_ok "$(installer_text installer.6a6491c0087c)"
    else
        print_err "$(installer_text installer.a30af262e485)"
        echo "  systemctl status gimnast"
        echo "  systemctl status gimnast-worker"
        echo "  journalctl -u gimnast -n 50"
        echo "  journalctl -u gimnast-worker -n 50"
        return 1
    fi
}

# ============================================================
# ПУНКТ 1: УСТАНОВКА
# ============================================================
do_install() {
    print_header "$(installer_text installer.e1a03930e0b8)"

    # Проверяем, не установлен ли уже
    if [ -d "$INSTALL_DIR" ] && [ -d "$INSTALL_DIR/.git" ]; then
        print_warn "$(installer_text installer.df667b1033d5 "$INSTALL_DIR")"
        if [ "$AUTO_MODE" = "1" ]; then
            print_warn "$(installer_text installer.8c71209d8aae)"
            reinstall_choice="1"
        else
            echo ""
            echo "$(installer_text installer.c44cc29499c0)"
            echo "$(installer_text installer.5a77abb145ad)"
            read -p "$(installer_text installer.76a00abc0241)" reinstall_choice || return 1
        fi
        if [ "$reinstall_choice" != "1" ]; then
            echo "$(installer_text installer.53b9d48aa1e8)"
            return 0
        fi
        REINSTALL_EXISTING=1
        ask_config
        write_config
        install_system_deps
        if ! do_hard_reset; then
            print_err "$(installer_text installer.2cbcc2687734)"
            return 1
        fi
        print_header "$(installer_text installer.48727aa820c5)"
        echo -e "$(installer_text installer.117d56129e16 "${GREEN}" "$INSTALL_DIR" "${NC}")"
        echo -e "$(installer_text installer.040db7c5bd1f "${GREEN}" "$INSTALL_DIR" "${NC}")"
        return 0
    fi

    # Запрашиваем настройки до начала установки
    ask_config

    # Установка системных зависимостей
    install_system_deps

    # Клонирование репозитория
    print_header "$(installer_text installer.0a1abbd0550c)"
    git clone "$REPO_URL" "$INSTALL_DIR" -q
    cd "$INSTALL_DIR"
    print_ok "$(installer_text installer.c360d3ff9037)"

    # Запись config.py
    write_config

    # Виртуальное окружение и зависимости
    setup_venv

    # Validate shipped static artifacts without Node, ACME or project creation.
    "$VENV_DIR/bin/python" -m web_tools.distribution verify

    # Настройка автозапуска
    setup_systemd

    # Запуск
    print_header "$(installer_text installer.82a0a5567ea8)"
    start_service

    print_header "$(installer_text installer.9d95ad86a63f)"
    echo -e "$(installer_text installer.117d56129e16 "${GREEN}" "$INSTALL_DIR" "${NC}")"
    echo -e "$(installer_text installer.7247c431dc66 "${GREEN}" "$VENV_DIR" "${NC}")"
    echo -e "$(installer_text installer.e44cf4d7d18f)"
    echo -e "$(installer_text installer.743299ca4453 "${CYAN}" "${NC}")"
    echo -e "$(installer_text installer.30f47371d988 "${CYAN}" "${NC}")"
    echo -e "$(installer_text installer.c918f4b07097 "${CYAN}" "${NC}")"
    echo -e "$(installer_text installer.9ffe745acdc4 "${CYAN}" "${NC}")"
    echo -e "$(installer_text installer.358108ea3037 "${CYAN}" "${NC}")"
}

# ============================================================
# ПУНКТ 2: ШТАТНОЕ МЯГКОЕ ОБНОВЛЕНИЕ (fast-forward)
# ============================================================
do_soft_update() {
    print_header "$(installer_text installer.20dfdecacae8)"

    if [ ! -d "$INSTALL_DIR/.git" ]; then
        print_err "$(installer_text installer.35f55e284076 "$INSTALL_DIR")"
        return 1
    fi

    # Provision the paired runtime before the managed transaction. This is
    # required when the downloaded current installer upgrades an older
    # installation that has worker.py but no worker unit yet.
    if ! setup_systemd; then
        print_err "$(installer_text installer.a265cab956e4)"
        return 1
    fi

    cd "$INSTALL_DIR"
    local requested_target="origin/main"
    if [ -n "$TARGET_COMMIT" ]; then
        requested_target="$TARGET_COMMIT"
    fi

    # The downloaded installer may run against an older installed updater.
    # Resolve the marked stage here as well so that version cannot skip the
    # first blocking commit before the target code takes over this policy.
    if ! git fetch -q origin; then
        print_err "$(installer_text installer.57504dc864a9)"
        return 1
    fi
    local resolved_target
    if ! resolved_target=$(git rev-parse --verify "${requested_target}^{commit}" 2>/dev/null); then
        print_err "$(installer_text installer.c9340f3d1a57 "$requested_target")"
        return 1
    fi
    local blocking_commit=""
    local commit_subject=""
    while IFS='|' read -r commit_hash commit_subject; do
        if [[ "$commit_subject" == \!* ]]; then
            blocking_commit="$commit_hash"
            break
        fi
    done < <(git log "HEAD..$resolved_target" --format='%H|%s' --reverse)

    if [ -n "$blocking_commit" ]; then
        requested_target="$blocking_commit"
        print_warn "$(installer_text installer.7a13d9e19cf6 "${blocking_commit:0:8}")"
    fi
    local update_args=(
        update
        --project-root "$INSTALL_DIR"
        --mode "installer_update"
        --target "$requested_target"
        --strategy "pull"
        --actor "installer"
        --service-name "gimnast"
    )
    if [ -n "$blocking_commit" ]; then
        update_args+=(--block-updates)
    fi

    # Keep the update quiescent even when the currently installed autonomous
    # runner predates paired-service management. The main unit installed above
    # will pull the worker back in after activation.
    if ! systemctl stop gimnast-worker; then
        print_err "$(installer_text installer.b2f5f795e060)"
        return 1
    fi

    local output
    if ! output=$(
        "$VENV_DIR/bin/python" -m bot.services.update_rollback "${update_args[@]}" 2>&1
    ); then
        systemctl start gimnast-worker > /dev/null 2>&1 || true
        print_err "$(installer_text installer.d3972dfde498)"
        echo "$output"
        return 1
    fi
    print_ok "$output"
    setup_systemd
}

# ============================================================
# ПУНКТ 3: АВАРИЙНАЯ ЖЁСТКАЯ ПЕРЕЗАПИСЬ (git fetch + reset)
# ============================================================
do_hard_reset() {
    print_header "$(installer_text installer.c061dc700faa)"

    if [ ! -d "$INSTALL_DIR/.git" ]; then
        print_err "$(installer_text installer.35f55e284076 "$INSTALL_DIR")"
        return 1
    fi

    echo -e "$(installer_text installer.a568332c954c "${RED}" "${NC}")"
    echo -e "$(installer_text installer.69512798acc8 "${YELLOW}" "${NC}")"
    if [ "$AUTO_MODE" = "1" ] || [ "$REINSTALL_EXISTING" = "1" ]; then
        confirm="y"
    else
        read -p "$(installer_text installer.f1fb835bae3f)" confirm || return 1
    fi
    if [[ ! "$confirm" =~ ^[YyДд]$ ]]; then
        echo "$(installer_text installer.f549848268cd)"
        return 0
    fi

    cd "$INSTALL_DIR"
    if ! acquire_update_operation_lock; then
        return 1
    fi

    if ! git fetch -q origin; then
        print_err "$(installer_text installer.cc0b7e8b2663)"
        release_update_operation_lock
        return 1
    fi

    local requested_target="origin/main"
    if [ -n "$TARGET_COMMIT" ]; then
        requested_target="$TARGET_COMMIT"
    fi
    local target
    if ! target=$(git rev-parse --verify "${requested_target}^{commit}" 2>/dev/null); then
        print_err "$(installer_text installer.81bd93b19c7c "$requested_target")"
        release_update_operation_lock
        return 1
    fi

    local mode="installer_reset"
    if ! "$VENV_DIR/bin/python" -m bot.services.update_rollback validate-target \
        --project-root "$INSTALL_DIR" --target "$target"; then
        print_err "$(installer_text installer.298504248e01)"
        release_update_operation_lock
        return 1
    fi
    if [ "$REINSTALL_EXISTING" = "1" ]; then
        mode="installer_reinstall"
    fi
    local service_was_active=0
    if systemctl is-active --quiet gimnast; then
        service_was_active=1
    fi
    systemctl stop gimnast-worker > /dev/null 2>&1 || true
    if ! systemctl stop gimnast; then
        print_err "$(installer_text installer.04e7570b296b)"
        release_update_operation_lock
        return 1
    fi

    UPDATE_SNAPSHOT_ID=""
    if ! prepare_update_snapshot "$mode" "$target"; then
        if [ "$service_was_active" = "1" ]; then
            systemctl start gimnast || true
        fi
        release_update_operation_lock
        return 1
    fi

    if ! git reset --hard "$target" -q; then
        print_err "$(installer_text installer.4369a8544312)"
        systemctl start gimnast || true
        release_update_operation_lock
        return 1
    fi

    if ! mark_update_snapshot_applied; then
        print_err "$(installer_text installer.4a9d82c855e3)"
        release_update_operation_lock
        return 1
    fi
    if ! git clean -fd -q \
        -e backup/ \
        -e config.py \
        -e custom_extensions/ \
        -e ui_project/ \
        -e web_runtime/ \
        -e python_runtime/ \
        -e database/gimnast.db \
        -e database/gimnast.db-wal \
        -e database/gimnast.db-shm \
        -e database/gimnast.db.files/ \
        -e logs/ \
        -e venv/; then
        print_err "$(installer_text installer.06d8b5506886)"
        release_update_operation_lock
        return 1
    fi
    print_ok "$(installer_text installer.64f02931dc63 "${target:0:8}")"

    if ! "$VENV_DIR/bin/python" -m pip install --upgrade -r requirements.txt -q; then
        print_err "$(installer_text installer.58b38017d022)"
        release_update_operation_lock
        return 1
    fi
    print_ok "$(installer_text installer.f0e985ff34a4)"

    if ! "$VENV_DIR/bin/python" -m web_tools.distribution verify; then
        print_err "$(installer_text installer.4536f2abc906)"
        release_update_operation_lock
        return 1
    fi

    if ! setup_systemd; then
        print_err "$(installer_text installer.a017e096b695)"
        release_update_operation_lock
        return 1
    fi

    if ! systemctl start gimnast; then
        print_err "$(installer_text installer.f4a487a60fd7)"
        release_update_operation_lock
        return 1
    fi
    sleep 2
    if systemctl is-active --quiet gimnast && systemctl is-active --quiet gimnast-worker; then
        print_ok "$(installer_text installer.d16c40617896)"
        release_update_operation_lock
        return 0
    fi

    print_err "$(installer_text installer.e641fe40ee22)"
    echo "  bash install.sh rollback SNAPSHOT_ID"
    release_update_operation_lock
    return 1
}

# ============================================================
# ПУНКТ 4: ОТКАТ ПО PRE-UPDATE BACKUP
# ============================================================
do_rollback() {
    print_header "$(installer_text installer.6c57830b1f7e)"

    if [ ! -d "$INSTALL_DIR/.git" ]; then
        print_err "$(installer_text installer.35f55e284076 "$INSTALL_DIR")"
        return 1
    fi
    cd "$INSTALL_DIR"
    local python_bin="$VENV_DIR/bin/python"
    if [ ! -x "$python_bin" ]; then
        python_bin=$(command -v python3 || true)
    fi
    if [ -z "$python_bin" ] || [ ! -x "$python_bin" ]; then
        print_err "$(installer_text installer.5b6607f572ea)"
        return 1
    fi

    local runner=""
    local candidate
    for candidate in "$INSTALL_DIR"/backup/pre_update/*/rollback_runner.py; do
        if [ ! -f "$candidate" ]; then
            continue
        fi
        if [ -z "$runner" ] || [ "$candidate" -nt "$runner" ]; then
            runner="$candidate"
        fi
    done
    if [ -z "$runner" ]; then
        print_err "$(installer_text installer.8cb9fb3836e2)"
        return 1
    fi

    if [ "$AUTO_MODE" = 1 ]; then
        "$python_bin" "$runner" rollback --snapshot-id "$1" \
            --project-root "$INSTALL_DIR" --service-name "gimnast"
    else
        "$python_bin" "$runner" interactive \
            --project-root "$INSTALL_DIR" --service-name "gimnast"
    fi
}

# ============================================================
# ПУНКТ 5: БЕЗОПАСНАЯ ОПЕРАЦИОННАЯ ДИАГНОСТИКА
# ============================================================
do_status() {
    print_header "$(installer_text installer.7fbacdf608cd)"

    if [ ! -d "$INSTALL_DIR/.git" ]; then
        print_err "$(installer_text installer.35f55e284076 "$INSTALL_DIR")"
        return 1
    fi

    local status_code=0
    local unit
    for unit in gimnast gimnast-worker; do
        local unit_state
        unit_state=$(systemctl is-active "$unit" 2>/dev/null || true)
        if [ "$unit_state" = "active" ]; then
            print_ok "$unit.service: active"
        else
            print_err "$unit.service: ${unit_state:-unknown}"
            status_code=1
        fi
    done

    local head
    head=$(git -C "$INSTALL_DIR" rev-parse --short=12 HEAD 2>/dev/null || true)
    if [ -n "$head" ]; then
        print_ok "Git HEAD: $head"
    else
        print_err "$(installer_text installer.9f4ff84b01e8)"
        status_code=1
    fi
    if [ -n "$(git -C "$INSTALL_DIR" status --porcelain 2>/dev/null)" ]; then
        print_warn "$(installer_text installer.9bac362de73a)"
    else
        print_ok "$(installer_text installer.2b23ad78c4ad)"
    fi

    local python_bin="$VENV_DIR/bin/python"
    if [ ! -x "$python_bin" ]; then
        print_err "$(installer_text installer.d615d65d02db "$python_bin")"
        return 1
    fi
    if "$python_bin" - "$DB_PATH" <<'PY'
import sqlite3
import sys

path = sys.argv[1]
with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as connection:
    quick = connection.execute("PRAGMA quick_check").fetchone()
    foreign_keys = connection.execute("PRAGMA foreign_key_check").fetchall()
if not quick or quick[0] != "ok" or foreign_keys:
    raise SystemExit(1)
PY
    then
        print_ok "SQLite: quick_check=ok, foreign_key_check=0"
    else
        print_err "$(installer_text installer.2486315990e7)"
        status_code=1
    fi

    echo ""
    echo "$(installer_text installer.68650f047df4)"
    echo "  journalctl -u gimnast -n 100 --no-pager"
    echo "  journalctl -u gimnast-worker -n 100 --no-pager"
    return "$status_code"
}

# ============================================================
# ГЛАВНОЕ МЕНЮ
# ============================================================
do_web_setup() {
    if [ ! -x "$VENV_DIR/bin/python" ]; then
        print_err "$(installer_text installer.796ef362ac46 "$INSTALL_DIR")"
        return 1
    fi
    cd "$INSTALL_DIR"
    "$VENV_DIR/bin/python" -m web_api.management setup "$@"
}

ask_web_setup() {
    local web_mode web_domain web_email web_origin web_bind web_port web_proxy
    echo "$(installer_text installer.34e0f5d610da)"
    echo "$(installer_text installer.ee1db2c1c8bb)"
    echo "$(installer_text installer.74e6c527d6ee)"
    read -r -p "$(installer_text installer.47837a70b961)" web_mode || return 1
    case "$web_mode" in
        1)
            read -r -p "$(installer_text installer.3ecd213893bb)" web_domain || return 1
            read -r -p "$(installer_text installer.fefc9f84a6ae)" web_email || return 1
            do_web_setup --proxy managed-nginx --domain "$web_domain" --email "$web_email" --agree-tos
            ;;
        2)
            read -r -p "$(installer_text installer.259fce048c6c)" web_origin || return 1
            read -r -p "$(installer_text installer.f94626b19379)" web_bind || return 1
            read -r -p "$(installer_text installer.bd297a3d342d)" web_port || return 1
            read -r -p "$(installer_text installer.e28878e61012)" web_proxy || return 1
            do_web_setup --proxy external --public-url "$web_origin" --backend-bind "$web_bind" --backend-port "$web_port" --trusted-proxy "$web_proxy"
            ;;
        *) print_err "$(installer_text installer.149d45ad7e13)"; return 1 ;;
    esac
}

do_web_tools_setup() {
    if [ ! -x "$VENV_DIR/bin/python" ]; then
        print_err "$(installer_text installer.479fe7e12799)"
        return 1
    fi
    cd "$INSTALL_DIR"
    if [ "${1:-}" = "--check-only" ]; then
        "$VENV_DIR/bin/python" -m web_tools.toolchain status
        return $?
    fi
    acquire_update_operation_lock || return 1
    local tools_status=0
    "$VENV_DIR/bin/python" -m web_tools.toolchain prepare "$@" || tools_status=$?
    release_update_operation_lock
    return "$tools_status"
}

show_menu() {
    if [ -t 1 ]; then clear || true; fi
    echo -e "${CYAN}"
    echo "  ╔═══════════════════════════════════════╗"
    echo "$(installer_text installer.0f452c87e692)"
    echo "  ╚═══════════════════════════════════════╝"
    echo -e "${NC}"
    echo "$(installer_text installer.57f7a4098e8b)"
    echo "$(installer_text installer.b0112870cc55)"
    echo "$(installer_text installer.abf892f267d3)"
    echo "$(installer_text installer.008385605a99)"
    echo "$(installer_text installer.daa9554c3e10)"
    echo "$(installer_text installer.4d0f3437848f)"
    echo "$(installer_text installer.73efa24c3ada)"
    echo ""
    echo "$(installer_text installer.7ee903682e2e)"
    echo ""
    read -p "$(installer_text installer.9f9a67a50de8)" choice || return 1

    case $choice in
        1) do_install ;;
        2) do_soft_update ;;
        3) do_hard_reset ;;
        4) do_rollback ;;
        5) do_status ;;
        6) ask_web_setup ;;
        7) do_web_tools_setup ;;
        0) echo "$(installer_text installer.19000bc8b3a5)"; exit 0 ;;
        *) echo "$(installer_text installer.eeb648a3817d)"; return 1 ;;
    esac
}

# Parse and validate unattended input before any installation changes.
if [ "$#" -gt 0 ]; then
    ACTION="$1"
    shift
    AUTO_MODE=1
    POSITIONAL=()
    while [ "$#" -gt 0 ]; do
        if [ "$1" = --language ]; then
            if [ "$LANGUAGE_EXPLICIT" = 1 ] || [ "$#" -lt 2 ] || [[ "$2" != ru && "$2" != en ]]; then
                print_err "$(installer_text installer.language.invalid)"; exit 1
            fi
            INSTALL_LANGUAGE="$2"; LANGUAGE_EXPLICIT=1; shift 2
        else
            POSITIONAL+=("$1"); shift
        fi
    done
    set -- "$ACTION" "${POSITIONAL[@]}"
    case "$ACTION" in
        install)
            if [ "${#POSITIONAL[@]}" -ne 2 ] || ! [[ "$2" =~ ^[0-9]+:[A-Za-z0-9_-]{20,}$ ]] || ! [[ "$3" =~ ^[1-9][0-9]*$ ]]; then
                print_err "$(installer_text installer.usage.install)"; exit 1
            fi ;;
        update|reset) if [ "${#POSITIONAL[@]}" -gt 1 ] || [[ "${POSITIONAL[0]:-}" == -* ]]; then exit 1; fi ;;
        status) if [ "${#POSITIONAL[@]}" -ne 0 ]; then exit 1; fi ;;
        rollback)
            if [ "${#POSITIONAL[@]}" -ne 1 ] || ! [[ "$2" =~ ^[A-Za-z0-9_-]+$ ]]; then
                print_err "$(installer_text installer.usage.rollback)"; exit 1
            fi ;;
        web-setup) if [ "${#POSITIONAL[@]}" -eq 0 ] && [ ! -t 0 ]; then print_err "$(installer_text installer.usage.web_setup)"; exit 1; fi ;;
        web-tools-setup|web-recover) ;;
        *) print_err "$(installer_text installer.usage.action)"; exit 1 ;;
    esac
fi
validate_language || exit 1

# Проверка root-прав
if [ "$EUID" -ne 0 ]; then
    print_err "$(installer_text installer.45fd859e3ecd)"
    exit 1
fi

# Проверка на автоматический режим (передан аргумент действия)
if [ -n "$1" ]; then
    ACTION="$1"
    export AUTO_MODE="1"
    
    case "$ACTION" in
        install)
            if [ -z "$2" ] || [ -z "$3" ]; then
                print_err "$(installer_text installer.1ddfdd2a8e98)"
                echo "$(installer_text installer.406751ad2e2b)"
                exit 1
            fi
            export BOT_TOKEN="$2"
            export ADMIN_ID="$3"
            do_install 
            ;;
        update)
            export TARGET_COMMIT="$2"
            if do_soft_update; then
                exit 0
            fi
            exit 1
            ;;
        reset)
            export TARGET_COMMIT="$2"
            if do_hard_reset; then
                exit 0
            fi
            exit 1
            ;;
        rollback)
            if do_rollback "$2"; then
                exit 0
            fi
            exit 1
            ;;
        status)
            if do_status; then
                exit 0
            fi
            exit 1
            ;;
        web-setup)
            shift
            if [ "$#" -eq 0 ]; then
                ask_web_setup
            else
                do_web_setup "$@"
            fi
            ;;
        web-tools-setup)
            shift
            do_web_tools_setup "$@"
            ;;
        web-recover)
            shift
            cd "$INSTALL_DIR"
            "$VENV_DIR/bin/python" -m web_api.management recover "$@"
            ;;
        *)
            print_err "$(installer_text installer.efdca846672c "$ACTION")"
            exit 1
            ;;
    esac
    exit 0
fi

show_menu
