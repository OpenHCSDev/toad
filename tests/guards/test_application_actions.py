"""Application declarations cannot regress to root actions, stores or rosters."""
import ast
from collections import defaultdict
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]/'src/toad'


def test_application_action_caller_deletion():
    retired={'save_settings','_save_settings','_apply_preference','get_main_screen',
             'capture_event','run_version_check','run_on_exit','settings_path',
             'last_ctrl_c_time','update_required','version_meta','InterfaceProvider'}
    for path in ROOT.rglob('*.py'):
        for node in ast.walk(ast.parse(path.read_text())):
            match node:
                case ast.Attribute(attr=attr) if attr in retired:
                    raise AssertionError((path,node.lineno,attr))
                case ast.FunctionDef(name=name) | ast.AsyncFunctionDef(name=name) if name in retired:
                    raise AssertionError((path,node.lineno,name))
    app=next(node for node in ast.parse((ROOT/'app.py').read_text()).body
             if isinstance(node,ast.ClassDef) and node.name=='ToadApp')
    assert app.end_lineno-app.lineno+1<=500
    assert not any(isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and n.name.startswith('action_')
                   for n in app.body)
    # Bindings derive from DeclaredWidgetActions; the app writes none by hand.
    assert not any(isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='BINDINGS'
                   for t in n.targets) for n in app.body)
    assert not any(isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='SCREENS'
                   for t in n.targets) for n in app.body)
    for path in ('application_actions.py','application_lifetime.py'):
        for node in ast.walk(ast.parse((ROOT/path).read_text())):
            if isinstance(node,ast.Call) and isinstance(node.func,ast.Attribute) and node.func.attr in ('run_worker','run_operation'):
                if node.args and isinstance(node.args[-1],ast.Call):
                    assert isinstance(node.args[-1].func,ast.Name) and node.args[-1].func.id=='partial',(path,node.lineno)
    for node in ast.walk(ast.parse((ROOT/'screens/settings.py').read_text())):
        match node:
            case ast.Call(func=ast.Attribute(attr='call_after_refresh'),
                          args=[ast.Attribute(attr='dismiss'), *_]):
                raise AssertionError('A refresh callback must not await its modal removal')


def test_message_style_and_attach_file_do_not_share_a_key():
    from formbridge.key_declarations import TextEntryMode
    from toad.prompt_actions import AttachFileAction
    from toad.screens.comms import MessageStyleAction
    style_keys = set(MessageStyleAction.keys.get(TextEntryMode, ()))
    attach_keys = set(AttachFileAction.keys.get(TextEntryMode, ()))
    assert style_keys and attach_keys, "both actions must declare TextEntryMode keys"
    collision = style_keys & attach_keys
    assert not collision, f"ctrl+t conflict: {collision} bound to both MessageStyleAction and AttachFileAction"
