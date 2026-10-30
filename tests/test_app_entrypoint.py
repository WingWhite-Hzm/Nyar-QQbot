import ast
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
import main
from nyar_bot.app import run_bot
from nyar_bot.config import AppConfig

ROOT = Path(__file__).resolve().parents[1]


class AppEntrypointTest(unittest.TestCase):
    def test_run_bot_constructs_only_qq_client(self):
        config = AppConfig("app", "secret", "admin", 40)
        factory, intents = Mock(), Mock()
        run_bot(config, client_factory=factory, intents_factory=intents)
        intents.assert_called_once_with(public_messages=True)
        factory.assert_called_once_with(intents=intents.return_value, admin_openid="admin", timeout=40)
        factory.return_value.run.assert_called_once_with(appid="app", secret="secret")

    def test_preflight_from_other_directory_never_imports_sdk_or_mutates_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "account.json").write_text(json.dumps({"appid": "a", "secret": "s"}))
            (root / "config.json").write_text(json.dumps({"admin_openid": "u", "ai": "BROKEN_SECRET"}))
            before = {p.name: p.read_bytes() for p in root.iterdir()}
            script = "import runpy,sys; sys.argv=" + repr([str(ROOT / 'main.py'),
                '--account','account.json','--config','config.json','--check-only']) + "; "
            script += "\ntry: runpy.run_path(sys.argv[0], run_name='__main__')\nexcept SystemExit as e: assert e.code == 0\n"
            script += "assert 'botpy' not in sys.modules; assert 'nyar_bot.bot' not in sys.modules"
            result = subprocess.run([sys.executable, '-c',
                'import sys; sys.path.insert(0,' + repr(str(ROOT)) + ');' + script],
                cwd=root, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn('BROKEN_SECRET', result.stdout + result.stderr)
            self.assertEqual({p.name: p.read_bytes() for p in root.iterdir()}, before)

    def test_removed_model_arguments_fail_before_startup(self):
        for args in (["--local-model", "secret.gguf"], ["--allow-enabled-domains", "2"]):
            with self.subTest(args=args), self.assertRaises(SystemExit) as error:
                main.main(args)
            self.assertEqual(error.exception.code, 2)

    def test_clean_process_can_import_and_roll_without_ai_sources(self):
        self.assertFalse((ROOT / 'nyar_bot/ai').exists())
        self.assertFalse((ROOT / 'services/dsh_gateway').exists())
        script = """
import sys
import importlib.abc
class RetiredImportAttempt(BaseException):
    pass
class RejectRetiredModules(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if any(fullname == p or fullname.startswith(p + '.') for p in
               ('nyar_bot.ai', 'services', 'dsh', 'fastapi', 'fastembed', 'uvicorn')):
            raise RetiredImportAttempt(fullname)
sys.meta_path.insert(0, RejectRetiredModules())
from nyar_bot.bot import NyarClient
from nyar_bot.config import AppConfig
from nyar_bot.core.dispatcher import dispatch_message
from nyar_bot.core.context import MessageContext
context = MessageContext(chat_type='private', event_type='test', chat_id='u',
    user_id='u', private_id='u', content='.r 1d1', clean_content='.r 1d1', message_id='m')
result = dispatch_message(context)
assert result and '1' in result[0].content
from dataclasses import replace
for content in ('普通聊天', '.ai on', '.rag query test'):
    assert dispatch_message(replace(context, content=content, clean_content=content)) == []
assert not any(n.startswith(('nyar_bot.ai', 'services.dsh', 'fastapi', 'fastembed', 'pydantic')) for n in sys.modules)
"""
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run([sys.executable, '-c', 'import sys;sys.path.insert(0,'+
                repr(str(ROOT))+');'+script], cwd=directory, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_runtime_sources_do_not_import_retired_services(self):
        forbidden = ('services', 'nyar_bot.ai', 'dsh', 'fastapi', 'uvicorn', 'fastembed')
        violations = []
        for path in [ROOT / 'main.py', *(ROOT / 'nyar_bot').rglob('*.py')]:
            for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
                if isinstance(node, ast.Import):
                    modules = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    modules = [node.module or '']
                else:
                    continue
                for module in modules:
                    if any(module == prefix or module.startswith(prefix + '.') for prefix in forbidden):
                        violations.append(f'{path.relative_to(ROOT)}:{node.lineno}: {module}')
        self.assertEqual(violations, [])
