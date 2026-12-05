"""Local, serialized installer entry point; external proxies remain owner-managed."""
from __future__ import annotations

import argparse
import json
import signal
import sys

from .setup_options import SetupError, SetupOptions, result
from .setup_preflight import SettingsStore, preflight
from .setup_system import System, setup_lock
from web_tools.paths import PROJECT_ROOT, local_path, publication_lock


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise SetupError('invalid_arguments', message, stage='arguments', exit_code=2)


def parser():
    value = Parser(description='Подключение HTTPS и подготовка инструментов сборки Кастомизатора «Гимнаста».')
    commands = value.add_subparsers(dest='command', required=True, parser_class=Parser)
    setup = commands.add_parser('setup')
    setup.add_argument('--proxy', required=True, choices=('managed-nginx', 'external'))
    setup.add_argument('--domain')
    setup.add_argument('--public-url')
    setup.add_argument('--email')
    setup.add_argument('--agree-tos', action='store_true')
    setup.add_argument('--backend-port', type=int)
    setup.add_argument('--backend-bind', default='127.0.0.1')
    setup.add_argument('--https-port', type=int)
    setup.add_argument('--listen-address')
    setup.add_argument('--trusted-proxy', action='append')
    setup.add_argument('--check-only', action='store_true')
    setup.add_argument('--output', choices=('json', 'text'), default='text')
    recovery = commands.add_parser('recover')
    recovery.add_argument('--output', choices=('json', 'text'), default='text')
    return value


def perform_setup(root, options, *, system=None, store=None):
    from .setup_apply import JOURNAL, apply, recover_interrupted_setup
    system, store = system or System(), store or SettingsStore(root)
    if options.check_only:
        if local_path(root / 'web_runtime', JOURNAL).exists():
            raise SetupError('setup_incomplete', 'Сначала выполните web-recover для незавершённой настройки.')
        checked = preflight(root, options, system, store)
        return result(checked[0], ok=True, code='preflight_ready', stage='preflight', **checked[-1])
    from bot.services.update_rollback import update_operation_lock
    with update_operation_lock(root), setup_lock(root), publication_lock(root / 'web_runtime'):
        recover_interrupted_setup(root, system=system, store=store, locked=True)
        return apply(root, preflight(root, options, system, store), system, store)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    output_json = '--output=json' in argv or '--output' in argv and argv[argv.index('--output') + 1:][:1] == ['json']
    options = None
    previous = signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
    try:
        args = parser().parse_args(argv)
        output_json = args.output == 'json'
        if args.command == 'setup':
            options = SetupOptions.parse(args)
            payload = perform_setup(PROJECT_ROOT, options)
        else:
            from .setup_apply import recover_interrupted_setup
            from bot.services.update_rollback import update_operation_lock
            with update_operation_lock(PROJECT_ROOT):
                changed = recover_interrupted_setup()
            payload = result(ok=True, code='recovered' if changed else 'nothing_to_recover', stage='recovery', changed=changed)
        status = 0
    except SetupError as error:
        payload = result(options, code=error.code, stage=error.stage, message=str(error), details=error.details)
        status = error.exit_code
    except (Exception, KeyboardInterrupt) as error:
        payload = result(options, code='setup_failed', stage='apply',
            message='Настройка не завершена. Сохранённый журнал при необходимости восстанавливается командой web-recover.',
            details={'error_type': type(error).__name__})
        status = 4
    finally:
        signal.signal(signal.SIGTERM, previous)
    if output_json:
        print(json.dumps(payload, ensure_ascii=False))
    else:
        if payload['code'] == 'ready':
            print('HTTPS проверен, инструменты сборки Кастомизатора готовы.', payload['public_url'])
        else:
            print(payload.get('message') or 'Результат: ' + payload['code'])
        if payload.get('routing'):
            print(json.dumps(payload['routing'], ensure_ascii=False, indent=2))
        if payload.get('tls_renewal') == 'external_owner':
            print('Сертификаты и продление обслуживает владелец внешнего прокси.')
    return status


if __name__ == '__main__':
    raise SystemExit(main())
