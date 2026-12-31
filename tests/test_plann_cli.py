## Check https://click.palletsprojects.com/en/8.1.x/testing/

import inspect
from datetime import datetime, timedelta
from unittest.mock import patch

import caldav
import pytest
from caldav import Todo
from click.testing import CliRunner

import plann.cli as cli_mod
import plann.commands as commands_mod
from plann.cli import _LazyCalendars, cli, delete, edit
from plann.commands import _process_add_args, _process_set_args, _set_task_attribs, _sort_key_function, _todos_missing
from tests.test_freebusy import FakeCalendar, _event, oslo


@pytest.mark.parametrize("command, function", [
    ('check-pinned', '_check_pinned'),
    ('check-due', '_check_due'),
    ('dismiss-panic', '_dismiss_panic'),
    ('split-huge-tasks', '_split_huge_tasks'),
    ('split-high-pri-tasks', '_split_high_pri_tasks'),
])
def test_interactive_cli_defaults_match_manage_tasks(command, function):
    """`plann interactive X` and `manage-tasks` (which calls the
    underlying function with its defaults) should behave the same"""
    signature = inspect.signature(getattr(commands_mod, function))
    calls = []
    with patch.object(cli_mod, function, lambda *a: calls.append(signature.bind(*a).arguments)), \
         patch.object(cli_mod, '_discover_calendars', lambda kwargs: []):
        res = CliRunner().invoke(cli, ['interactive', command])
    assert res.exit_code == 0, res.output
    [args] = calls
    for name, param in signature.parameters.items():
        if param.default is not inspect.Parameter.empty:
            assert args[name] == param.default, name


def test_check_due_looks_24h_ahead():
    assert inspect.signature(commands_mod._check_due).parameters['lookahead'].default == '24h'


def _make_todo(uid, *, category=False, due=False, priority=False, dtstart=False):
    lines = ["UID:" + uid, "SUMMARY:task " + uid, "STATUS:NEEDS-ACTION"]
    if category:
        lines.append("CATEGORIES:work")
    if dtstart:
        lines.append("DTSTART:20250101T100000Z")
    if due:
        lines.append("DUE:20250102T100000Z")
    if priority:
        lines.append("PRIORITY:5")
    obj = Todo()
    obj.data = (
        "BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//Example Corp.//CalDAV Client//EN\n"
        "BEGIN:VTODO\n" + "\n".join(lines) + "\nEND:VTODO\nEND:VCALENDAR"
    )
    return obj


class _FakeCtx:
    def __init__(self):
        self.obj = {'calendars': [], 'objs': []}


def _check_due_with(todos, limit):
    """run _check_due over the given todos, return the ones it asks about"""
    def select(ctx, **kwargs):
        assert 'limit' not in kwargs, "the limit should apply after the client side filtering"
        ctx.obj['objs'] = list(todos)
    asked = []
    with patch.object(commands_mod, '_select', select), \
         patch.object(commands_mod, '_interactive_edit', asked.append):
        commands_mod._check_due(_FakeCtx(), limit=limit)
    return asked


def test_check_due_warns_when_tasks_are_left_out(capsys):
    todos = [_make_todo(f"t{i}", due=True, dtstart=True) for i in range(5)]
    assert _check_due_with(todos, limit=3) == todos[:3]
    out = capsys.readouterr().out
    assert '5 tasks are due' in out
    assert 'dismiss-panic' in out


def test_check_due_no_warning_within_limit(capsys):
    todos = [_make_todo(f"t{i}", due=True, dtstart=True) for i in range(3)]
    assert _check_due_with(todos, limit=3) == todos
    assert capsys.readouterr().out == ''


def test_todos_missing():
    """_todos_missing keeps only the tasks where the property is absent."""
    with_cat = _make_todo('a', category=True)
    without_cat = _make_todo('b')
    result = _todos_missing([with_cat, without_cat], 'categories')
    assert [str(o.icalendar_component['UID']) for o in result] == ['b']


def test_set_task_attribs_fetches_once():
    """set-task-attribs must fetch the task list once and filter client-side
    per attribute, not issue a fresh server select per attribute (code review
    E4)."""
    ## fully-specified todos => nothing is missing => no interactive prompting
    todos = [_make_todo(uid, category=True, due=True, priority=True, dtstart=True)
             for uid in ('a', 'b', 'c')]
    calls = []

    def fake_select(ctx, **kwargs):
        calls.append(kwargs)
        ctx.obj['objs'] = list(todos)

    ctx = _FakeCtx()
    with patch.object(commands_mod, '_select', fake_select):
        _set_task_attribs(ctx)
    assert len(calls) == 1, f"expected a single fetch, got {len(calls)}"


def test_set_task_attribs_prompts_missing_attribute():
    """A task missing only a category is prompted for it (and only it), and
    the entered category is saved - the single-fetch refactor still drives the
    interactive flow."""
    ## has due/priority/dtstart, lacks only a category
    todo = _make_todo('a', due=True, priority=True, dtstart=True)

    def fake_select(ctx, **kwargs):
        ctx.obj['objs'] = [todo]

    ctx = _FakeCtx()
    with patch.object(commands_mod, '_select', fake_select), \
         patch.object(todo, 'save') as save, \
         patch('plann.commands.click.echo'), \
         patch('plann.commands.click.prompt', return_value='work') as prompt:
        _set_task_attribs(ctx)

    ## exactly one prompt (the missing category), and it got persisted
    assert prompt.call_count == 1
    save.assert_called_once()
    assert 'work' in todo.data


def test_set_task_attribs_skips_completed():
    """A task marked "completed!" at the category prompt must not be
    prompted for again for due/priority/duration - the task list is fetched
    once, so the completed task must be dropped from it."""
    todo = _make_todo('a')

    def fake_select(ctx, **kwargs):
        ctx.obj['objs'] = [todo]

    ctx = _FakeCtx()
    with patch.object(commands_mod, '_select', fake_select), \
         patch.object(todo, 'save'), \
         patch('plann.commands.click.echo'), \
         patch('plann.commands.click.prompt', return_value='completed!') as prompt:
        _set_task_attribs(ctx)

    assert prompt.call_count == 1
    assert todo.icalendar_component['STATUS'] == 'COMPLETED'


def test_set_task_attribs_skips_completed_at_duration():
    """A task given a due date, then marked "completed!" at the priority
    prompt, must not come back at the duration prompt via the due step's
    returned list."""
    todo = _make_todo('a', category=True)

    def fake_select(ctx, **kwargs):
        ctx.obj['objs'] = [todo]

    def fake_procrastinate(objs, due, **kwargs):
        objs[0].icalendar_component.add('DUE', due)

    ctx = _FakeCtx()
    with patch.object(commands_mod, '_select', fake_select), \
         patch.object(commands_mod, '_procrastinate', fake_procrastinate), \
         patch.object(todo, 'save'), \
         patch('plann.commands.click.echo'), \
         patch('plann.commands.click.prompt', side_effect=['+2d', 'completed!']) as prompt:
        _set_task_attribs(ctx)

    assert prompt.call_count == 2

_TODO = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Example Corp.//CalDAV Client//EN
BEGIN:VTODO
UID:{uid}
DTSTAMP:19970901T130000Z
SUMMARY:task {uid}
PRIORITY:{priority}
END:VTODO
END:VCALENDAR"""


def _todo(uid, priority):
    obj = Todo()
    obj.data = _TODO.format(uid=uid, priority=priority)
    return obj


def test_sort_key_function_priority():
    """A bare property name sorts on that icalendar property."""
    reverse, fkey = _sort_key_function('PRIORITY')
    assert reverse is False
    objs = [_todo('a', 3), _todo('b', 1), _todo('c', 2)]
    objs.sort(key=fkey)
    assert [str(o.icalendar_component['UID']) for o in objs] == ['b', 'c', 'a']


def test_sort_key_function_reverse():
    """A leading '-' reverses the sort."""
    reverse, fkey = _sort_key_function('-PRIORITY')
    assert reverse is True
    objs = [_todo('a', 3), _todo('b', 1), _todo('c', 2)]
    objs.sort(key=fkey, reverse=reverse)
    assert [str(o.icalendar_component['UID']) for o in objs] == ['a', 'c', 'b']


def test_sort_key_function_compiles_template_once():
    """A template sort key must be compiled once, not rebuilt on every
    comparison during the sort (code review E2)."""
    objs = [_todo(uid, p) for uid, p in (('a', 3), ('b', 1), ('c', 2), ('d', 5), ('e', 4))]
    with patch('plann.commands.Template', wraps=commands_mod.Template) as template_cls:
        reverse, fkey = _sort_key_function('{PRIORITY}')
        objs.sort(key=fkey, reverse=reverse)
    assert template_cls.call_count == 1
    assert [str(o.icalendar_component['UID']) for o in objs] == ['b', 'c', 'a', 'e', 'd']


_TODO_DUE = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Example Corp.//CalDAV Client//EN
BEGIN:VTODO
UID:{uid}
DTSTAMP:19970901T130000Z
SUMMARY:task {uid}
{due}END:VTODO
END:VCALENDAR"""


def _todo_due(uid, due):
    obj = Todo()
    obj.data = _TODO_DUE.format(uid=uid, due=f"{due}\n" if due else "")
    return obj


def _due_mix():
    """A UTC timestamp, a date, a floating timestamp, a timestamp in a
    named timezone and a task without DUE (issue #65)."""
    return [
        _todo_due('none', None),
        _todo_due('ts', 'DUE:20261203T100000Z'),
        _todo_due('date', 'DUE;VALUE=DATE:20261202'),
        _todo_due('floating', 'DUE:20261204T090000'),
        _todo_due('oslo', 'DUE;TZID=Europe/Oslo:20261130T120000'),
    ]


def test_sort_key_function_date_properties():
    """`--sort-key DUE` sorted on raw vDDDTypes, which crashed with
    TypeError; dates, timestamps and missing values mixed must sort, with
    the missing ones last (issue #65)."""
    reverse, fkey = _sort_key_function('DUE')
    objs = _due_mix()
    objs.sort(key=fkey, reverse=reverse)
    assert [str(o.icalendar_component['UID']) for o in objs] == ['oslo', 'date', 'ts', 'floating', 'none']


def test_sort_key_function_date_properties_reverse():
    """A reversed date sort still puts the items without the property last."""
    reverse, fkey = _sort_key_function('-DUE')
    objs = _due_mix()
    objs.sort(key=fkey, reverse=reverse)
    assert [str(o.icalendar_component['UID']) for o in objs] == ['floating', 'ts', 'date', 'oslo', 'none']


def test_sort_key_function_missing_property():
    """A plain property missing on some items sorts them last instead of
    comparing None with the values."""
    objs = [_todo('a', 3), _todo_due('none', None), _todo('b', 1)]
    reverse, fkey = _sort_key_function('PRIORITY')
    objs.sort(key=fkey, reverse=reverse)
    assert [str(o.icalendar_component['UID']) for o in objs] == ['b', 'a', 'none']


@pytest.mark.parametrize("prop, earlier, later", [
    ('CATEGORIES', 'CATEGORIES:A\nCATEGORIES:B', 'CATEGORIES:A,Z'),
    ('COMMENT', 'COMMENT:alpha\nCOMMENT:beta', 'COMMENT:delta'),
    ('RRULE', 'RRULE:FREQ=DAILY', 'RRULE:FREQ=WEEKLY'),
    ('EXDATE', 'EXDATE:20270201T120000Z\nEXDATE;VALUE=DATE:20250101', 'EXDATE:20260101T120000Z'),
    ('RDATE', 'RDATE:20270201T120000Z,20250101T120000Z', 'RDATE:20260101T120000Z'),
    ('RDATE', 'RDATE;VALUE=PERIOD:20250101T120000Z/PT1H', 'RDATE:20260101T120000Z'),
])
def test_sort_key_function_multiple_values(prop, earlier, later):
    objs = [_todo_due('missing', None), _todo_due('b', later), _todo_due('a', earlier)]
    for key, expected in [(prop, ['a', 'b', 'missing']), ('-' + prop, ['b', 'a', 'missing'])]:
        reverse, fkey = _sort_key_function(key)
        ordered = sorted(objs, key=fkey, reverse=reverse)
        assert [str(o.icalendar_component['UID']) for o in ordered] == expected


def test_sort_key_function_due_from_duration():
    """A task with DTSTART and DURATION but no DUE line is due at
    DTSTART + DURATION (RFC 5545), and sorts there with `--sort-key DUE`."""
    objs = [
        _todo_due('late', 'DUE:20261203T100000Z'),
        _todo_due('computed', 'DTSTART:20261202T100000Z\nDURATION:PT1H'),
        _todo_due('early', 'DUE:20261201T100000Z'),
    ]
    reverse, fkey = _sort_key_function('DUE')
    objs.sort(key=fkey, reverse=reverse)
    assert [str(o.icalendar_component['UID']) for o in objs] == ['early', 'computed', 'late']


def test_sort_key_function_mixed_date_types():
    """A task with a date DTSTART and a timestamp DUE makes the icalendar
    helpers raise InvalidCalendar; it must still sort on its DUE."""
    objs = [
        _todo_due('late', 'DUE:20261205T100000Z'),
        _todo_due('mixed', 'DTSTART;VALUE=DATE:20261201\nDUE:20261203T100000Z'),
        _todo_due('early', 'DUE:20261201T100000Z'),
    ]
    for skey, expected in (('DUE', ['early', 'mixed', 'late']), ('DTSTART', ['mixed', 'early', 'late'])):
        reverse, fkey = _sort_key_function(skey)
        objs.sort(key=fkey, reverse=reverse)
        assert [str(o.icalendar_component['UID']) for o in objs] == expected


def test_sort_key_function_duration_property():
    """A DURATION sorts as a timedelta, also on a task without DTSTART,
    where the icalendar helper gives up and the raw property is used."""
    objs = [_todo_due('long', 'DURATION:PT2H'), _todo_due('short', 'DURATION:PT30M')]
    reverse, fkey = _sort_key_function('DURATION')
    objs.sort(key=fkey, reverse=reverse)
    assert [str(o.icalendar_component['UID']) for o in objs] == ['short', 'long']


def test_configure_command_registered():
    """The interactive configuration is wired into the click CLI as
    `plann configure` (code review C8 re-wiring)."""
    assert 'configure' in cli.commands


def test_update_config_command_dropped():
    """`interactive update-config` never did anything but raise
    NotImplementedError; `plann configure` is the configuration command."""
    assert 'update-config' not in cli.commands['interactive'].commands


def test_lazy_calendars_resolves_once():
    """_LazyCalendars defers discovery until first use, then caches it."""
    calls = []

    def discover():
        calls.append(1)
        return ['a', 'b']

    lazy = _LazyCalendars(discover)
    assert calls == []          ## not resolved just by constructing
    assert len(lazy) == 2       ## first access triggers discovery
    assert list(lazy) == ['a', 'b']
    assert lazy[0] == 'a'
    assert bool(lazy) is True
    assert calls == [1]         ## resolved exactly once


def test_calendar_discovery_deferred_for_help():
    """Showing subcommand --help must not trigger calendar discovery (which
    talks to the network), even with a caldav_url given (code review E1)."""
    calls = []
    orig = cli_mod.find_calendars

    def spy(*a, **k):
        calls.append(1)
        return orig(*a, **k)

    cli_mod.find_calendars = spy
    try:
        res = CliRunner().invoke(
            cli, ['--skip-config', '--caldav-url', 'http://example.invalid/', 'select', '--help'])
        assert res.exit_code == 0, res.output
        assert calls == [], "discovery should be deferred when only showing help"
    finally:
        cli_mod.find_calendars = orig


def _option_names(cmd):
    names = set()
    for param in cmd.params:
        names.update(param.opts)
    return names


def _find_option(cmd, name):
    for param in cmd.params:
        if name in param.opts:
            return param
    return None


def test_edit_exposes_comma_list_options():
    """categories and resources are both exposed in singular + plural for both
    add (append) and the existing set (replace) verbs - so the user does not
    have to remember which form to use."""
    names = _option_names(edit)
    for opt in (
        '--add-category',
        '--add-categories',
        '--add-resource',
        '--add-resources',
        '--set-category',
        '--set-categories',
        '--set-resources',
    ):
        assert opt in names, f"missing {opt}"


def test_no_set_resource_singular():
    """There is deliberately no --set-resource (singular replace)."""
    assert '--set-resource' not in _option_names(edit)


def test_set_category_marked_deprecated():
    """--set-category keeps working (it appends) but its help flags it as
    deprecated in favour of --add-category / --set-categories."""
    opt = _find_option(edit, '--set-category')
    assert opt is not None
    assert 'deprecat' in (opt.help or '').lower()


def test_process_add_args():
    """--add-* options are collected as (canonical_property, tokens) to append:
    plural splits on comma, singular keeps it literal."""
    kwargs = {
        'add_category': ('a,b',),
        'add_categories': ('x,y',),
        'add_resource': ('R1,R2',),
        'add_resources': ('S1,S2',),
        'set_summary': 'unrelated',
    }
    result = _process_add_args(kwargs)
    assert ('categories', ['a,b']) in result
    assert ('categories', ['x', 'y']) in result
    assert ('resources', ['R1,R2']) in result
    assert ('resources', ['S1', 'S2']) in result
    ## add_* keys are consumed; unrelated keys are left untouched
    assert not any(k.startswith('add_') for k in kwargs)
    assert 'set_summary' in kwargs


def test_singular_comma_warns(caplog):
    """A comma in a singular --add-category/--add-resource/--set-category value
    is kept literally (one category containing a comma) - that is intended,
    but almost always a typo for the plural form, so it is warned about."""
    _process_add_args({'add_category': ('a,b',), 'add_resource': ('R1,R2',)})
    ctx = type('Ctx', (), {'obj': {}})()
    _process_set_args(ctx, {'set_category': ('c,d',)})
    warnings = [r.getMessage() for r in caplog.records if r.levelname == 'WARNING']
    for opt, value, plural in (('--add-category', 'a,b', '--add-categories'),
                               ('--add-resource', 'R1,R2', '--add-resources'),
                               ('--set-category', 'c,d', '--set-categories')):
        assert any(f"{opt}={value} " in w and f"{plural}={value} " in w for w in warnings), opt


def test_repeated_plural_comma_warns(caplog):
    """The plural form splits on comma only when given once: repeated, a comma
    is kept literally, like in the singular form - warn about that too."""
    _process_add_args({'add_categories': ('a,b', 'c')})
    ctx = type('Ctx', (), {'obj': {}})()
    _process_set_args(ctx, {'set_categories': ('d', 'e,f')})
    warnings = [r.getMessage() for r in caplog.records if r.levelname == 'WARNING']
    assert any('--add-categories' in w and 'a,b' in w and 'one category ' in w for w in warnings)
    assert any('--set-categories' in w and 'e,f' in w for w in warnings)


def test_no_comma_warning_for_plural_or_plain_values(caplog):
    _process_add_args({'add_categories': ('a,b',), 'add_category': ('a',)})
    ctx = type('Ctx', (), {'obj': {}})()
    _process_set_args(ctx, {'set_categories': ('c,d',), 'set_category': ('e',),
                            'set_comment': ('f,g',)})
    ## a bare string is always split on comma, so nothing to warn about
    _process_set_args(ctx, {'set_category': 'g,h'})
    assert not [r for r in caplog.records if r.levelname == 'WARNING']


class _FakeCalNotFound:
    """A calendar that never has the requested uid."""
    def get_object_by_uid(self, uid):
        raise caldav.error.NotFoundError(uid)


def test_select_warns_on_missing_uid():
    """By default, a --uid that matches nothing in any calendar produces a
    warning naming the missing uid (https://github.com/tobixen/plann/issues/42)."""
    ctx = _FakeCtx()
    ctx.obj['calendars'] = [_FakeCalNotFound()]
    with patch('plann.commands.click.echo') as echo:
        commands_mod._select(ctx, uid=('asdf',))
    assert any('asdf' in str(c.args[0]) for c in echo.call_args_list), \
        "expected a warning naming the missing uid"
    ## warnings go to stderr so they do not pollute scriptable stdout
    assert all(c.kwargs.get('err') for c in echo.call_args_list)


def test_select_no_warn_on_missing_uid():
    """--no-warn-on-missing-uid restores the old silent behaviour."""
    ctx = _FakeCtx()
    ctx.obj['calendars'] = [_FakeCalNotFound()]
    with patch('plann.commands.click.echo') as echo:
        commands_mod._select(ctx, uid=('asdf',), warn_on_missing_uid=False)
    assert echo.call_count == 0


def test_select_no_warn_when_uid_found():
    """A uid that is found produces no missing-uid warning."""
    todo = _make_todo('a')

    class _FakeCalFound:
        def get_object_by_uid(self, uid):
            return todo

    ctx = _FakeCtx()
    ctx.obj['calendars'] = [_FakeCalFound()]
    with patch('plann.commands.click.echo') as echo:
        commands_mod._select(ctx, uid=('a',))
    assert echo.call_count == 0
    assert ctx.obj['objs'] == [todo]


def test_delete_reports_deleted_item():
    """delete must tell the user what it did - deleting a selected item should
    name it and actually call .delete()
    (https://github.com/tobixen/plann/issues/42)."""
    todo = _make_todo('a')
    with patch.object(todo, 'delete') as deleted:
        res = CliRunner().invoke(delete, obj={'objs': [todo]})
    assert res.exit_code == 0, res.output
    deleted.assert_called_once()
    assert 'task a' in res.output


def test_delete_reports_empty_selection():
    """delete on an empty selection (e.g. --uid matched nothing) must say so
    rather than silently producing no output
    (https://github.com/tobixen/plann/issues/42)."""
    res = CliRunner().invoke(delete, obj={'objs': []})
    assert res.exit_code == 0, res.output
    assert res.output.strip(), "expected some feedback on an empty selection"


def test_freebusyhack_marked_deprecated():
    """--freebusyhack is superseded by the freebusy-sync command."""
    opt = _find_option(cli.commands['select'], '--freebusyhack')
    assert 'deprecat' in (opt.help or '').lower()


def test_freebusy_sync_command():
    """freebusy-sync copies from the selected calendars into the first
    calendar of --to-section, clipping with --hours and --weekdays-only."""
    day = (datetime.now(oslo) + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    while day.weekday() > 4:
        day += timedelta(days=1)
    source = FakeCalendar([_event(start=day.replace(hour=7), end=day.replace(hour=10))])
    target = FakeCalendar()
    sections = []

    def section_calendars(ctx, section):
        sections.append(section)
        return [target]

    ## --implicit-timezone sets the process-wide tz; restore it for later tests
    with patch.object(cli_mod, '_discover_calendars', lambda kwargs: [source]), \
         patch.object(cli_mod, '_section_calendars', section_calendars), \
         patch.object(cli_mod.tz, '_implicit_timezone', cli_mod.tz.implicit_timezone), \
         patch.object(cli_mod.tz, '_store_timezone', cli_mod.tz.store_timezone):
        res = CliRunner().invoke(cli, [
            '--implicit-timezone', 'Europe/Oslo', 'freebusy-sync', '--to-section', 'work',
            '--summary', 'event from the personal calendar', '--hours', '9-16', '--weekdays-only'])
    assert res.exit_code == 0, res.output
    assert sections == ['work']
    assert 'added 1' in res.output
    assert 'dry run' not in res.output
    [copy] = target.components()
    assert copy['DTSTART'].dt == day.replace(hour=9)
    assert copy['DTEND'].dt == day.replace(hour=10)
    assert str(copy['X-PYCAL-FREEBUSY-SOURCE']) == 'default'


def _run_freebusy_sync(source_calendars, target_calendars, *args, config=None):
    config = config or {'work': {}}
    with patch.object(cli_mod, '_discover_calendars', lambda kwargs: list(source_calendars)), \
         patch.object(cli_mod, 'read_config', lambda *a, **k: config), \
         patch.object(cli_mod, 'find_calendars', lambda *a, **k: list(target_calendars)), \
         patch.object(cli_mod.tz, '_implicit_timezone', cli_mod.tz.implicit_timezone), \
         patch.object(cli_mod.tz, '_store_timezone', cli_mod.tz.store_timezone):
        return CliRunner().invoke(cli, ['freebusy-sync', '--to-section', 'work', '--summary', 'x', *args])


def test_freebusy_sync_needs_exactly_one_target():
    res = _run_freebusy_sync([FakeCalendar()], [FakeCalendar(), FakeCalendar()])
    assert res.exit_code != 0
    assert 'exactly one' in res.output


def test_freebusy_sync_aborts_without_source_calendars():
    target = FakeCalendar()
    res = _run_freebusy_sync([], [target])
    assert res.exit_code != 0
    assert target.objects == []


def test_freebusy_sync_rejects_bad_hours():
    res = _run_freebusy_sync([FakeCalendar()], [FakeCalendar()], '--hours', '9-25')
    assert res.exit_code != 0
    assert '--hours' in res.output


def test_freebusy_sync_dry_run_wording():
    res = _run_freebusy_sync([FakeCalendar()], [FakeCalendar()], '--dry-run')
    assert res.exit_code == 0, res.output
    assert res.output.startswith('dry run, nothing changed: added 0')


def test_freebusy_sync_discovers_with_raise_errors():
    """A source that fails to load must abort the run, not count as empty."""
    seen = {}

    def discover(kwargs):
        seen['raise_errors'] = kwargs['raise_errors']
        return [FakeCalendar()]

    with patch.object(cli_mod, '_discover_calendars', discover), \
         patch.object(cli_mod, '_section_calendars', lambda ctx, section: [FakeCalendar()]):
        res = CliRunner().invoke(cli, ['freebusy-sync', '--to-section', 'work', '--summary', 'x'])
    assert res.exit_code == 0, res.output
    assert seen['raise_errors'] is True


def test_freebusyhack_warns(caplog):
    ctx = _FakeCtx()
    commands_mod._select(ctx, freebusyhack='busy')
    assert 'deprecated' in caplog.text


def _family(**kwargs):
    """A parent 'p' with a recurring child 'c', related both ways"""
    parent = _make_todo('p', **kwargs)
    parent.icalendar_component.add('RELATED-TO', 'c', parameters={'RELTYPE': 'CHILD'})
    child = _make_todo('c', **kwargs)
    child.icalendar_component.add('RELATED-TO', 'p', parameters={'RELTYPE': 'PARENT'})
    child.icalendar_component.add('RRULE', {'FREQ': 'YEARLY'})
    return parent, child


def _record_completions(calls):
    """Stands in for Todo.complete: records (uid, handle_rrule) and, like a
    recurring task that advanced, leaves the child pending"""
    def complete(self, completion_timestamp=None, handle_rrule=False, rrule_mode='safe'):
        calls.append((str(self.icalendar_component['UID']), bool(handle_rrule)))
        if 'RRULE' not in self.icalendar_component:
            self._complete_ical(completion_timestamp=datetime.now().astimezone())
    return complete


def test_set_task_attribs_completed_parent_completes_selected_child():
    """completed! on a parent completes the child in the selection - once,
    honouring its RRULE - and the child is not prompted for afterwards"""
    parent, child = _family()

    def fake_select(ctx, **kwargs):
        ctx.obj['objs'] = [parent, child]

    calls = []
    ctx = _FakeCtx()
    with patch.object(commands_mod, '_select', fake_select), \
         patch.object(Todo, 'save'), \
         patch.object(Todo, 'complete', _record_completions(calls)), \
         patch('plann.commands.click.echo'), \
         patch('plann.commands.click.prompt', return_value='completed!') as prompt:
        _set_task_attribs(ctx)

    assert prompt.call_count == 1
    assert calls == [('c', True), ('p', True)]


def test_interactive_edit_complete_parent_completes_selected_child():
    """`edit --interactive`: completing the parent completes the selected
    child object itself (so the save at the end of the loop does not write
    a stale copy back), once, and the child is not prompted for"""
    parent, child = _family(due=True, dtstart=True)
    ctx = _FakeCtx()
    ctx.obj['objs'] = [parent, child]
    ctx.obj['set_args'] = {}
    calls = []
    with patch.object(Todo, 'save'), \
         patch.object(Todo, 'complete', _record_completions(calls)), \
         patch('plann.interactive.click.echo'), \
         patch('plann.commands.click.echo'), \
         patch('plann.interactive.click.prompt', side_effect=['complete']) as prompt:
        commands_mod._edit(ctx, interactive=True)

    assert prompt.call_count == 1
    assert calls == [('c', True), ('p', True)]


class _FamilyCalendar:
    """Hands out a fresh copy of the task on every lookup, like a server"""
    url = 'https://calendar.example.com/tasks/'

    def __init__(self, objs):
        self.data = {str(o.icalendar_component['UID']): o.data for o in objs}

    def object_by_uid(self, uid):
        obj = Todo()
        obj.data = self.data[uid]
        obj.parent = self
        return obj
    get_object_by_uid = object_by_uid


def test_mass_interactive_edit_complete_parent_and_child_completes_child_once():
    """`edit --multi-edit` with both parent and recurring child marked
    complete: the child advances once, not once with the parent and once
    on its own line"""
    parent, child = _family(due=True)
    cal = _FamilyCalendar([parent, child])
    parent.parent = child.parent = cal
    calls = []
    with patch.object(Todo, 'save'), \
         patch.object(Todo, 'complete', _record_completions(calls)), \
         patch('plann.interactive.click.echo'), \
         patch('plann.interactive._editor', return_value="complete p: task p\ncomplete c: task c\n"):
        commands_mod._mass_interactive_edit([parent, child])
    assert calls == [('c', True), ('p', True)]


def test_edit_complete_selection_with_parent_and_child_completes_child_once():
    """`select ... edit --complete` holding parent and recurring child, in
    either order: the child is completed once"""
    for order in ((0, 1), (1, 0)):
        family = _family(due=True)
        ctx = _FakeCtx()
        ctx.obj['objs'] = [family[i] for i in order]
        ctx.obj['set_args'] = {}
        calls = []
        with patch.object(Todo, 'save'), \
             patch.object(Todo, 'complete', _record_completions(calls)), \
             patch('plann.commands.click.echo'):
            commands_mod._edit(ctx, complete=True)
        assert calls == [('c', True), ('p', True)]


def test_mass_interactive_edit_works_on_tasks_fetched_after_editing():
    """The editor may stay open for a while; a line acts on the task as it
    is on the server when the editor closes, not on the listed copy"""
    task = _make_todo('t', due=True)
    cal = _FamilyCalendar([task])
    task.parent = cal
    saved = []
    with patch.object(Todo, 'save', lambda self: saved.append(self)), \
         patch('plann.interactive._editor', return_value="set priority=3 t: task t\n"):
        commands_mod._mass_interactive_edit([task])
    assert len(saved) == 1
    assert saved[0] is not task
    assert saved[0].icalendar_component['PRIORITY'] == 3


def test_edit_sets_both_dtstart_and_due():
    """`edit --set-dtstart X --set-due Y` ends up with exactly X and Y, in
    whatever order the options come: moving DUE used to shift the DTSTART
    that had just been set by the old duration"""
    dtstart = '2025-01-10 10:00:00'
    due = '2025-01-10 12:00:00'
    for kwargs in ({'set_dtstart': dtstart, 'set_due': due}, {'set_due': due, 'set_dtstart': dtstart}):
        obj = _make_todo('t', dtstart=True, due=True)
        ctx = _FakeCtx()
        ctx.obj['objs'] = [obj]
        with patch.object(Todo, 'save'):
            commands_mod._edit(ctx, **kwargs)
        comp = obj.icalendar_component
        assert comp['DTSTART'].dt == datetime(2025, 1, 10, 10).astimezone()
        assert comp['DUE'].dt == datetime(2025, 1, 10, 12).astimezone()


def test_config_file_reaches_caldav(tmp_path, monkeypatch):
    """The config file goes to caldav with each section, also as `~/...`,
    so a password_command in it can run."""
    import sys
    monkeypatch.setenv("HOME", str(tmp_path))
    config_file = tmp_path / "calendar.conf"
    config_file.write_text(
        "default:\n"
        "  caldav_url: https://calendar.example.com/dav\n"
        f"  caldav_password_command: ['{sys.executable}', '-c', \"print('s3cr3t')\"]\n")
    config_file.chmod(0o600)
    with patch('caldav.get_calendars', return_value=[]) as get_calendars:
        res = CliRunner().invoke(cli, ['-c', '~/calendar.conf', 'list-calendars'])
    assert 'Traceback' not in res.output, res.output
    passwords = [c.kwargs.get('password') for c in get_calendars.call_args_list]
    assert 's3cr3t' in passwords, res.output


def test_config_section_with_inherits(tmp_path):
    """A section that inherits from another reaches caldav merged, rather
    than being skipped as "not a leaf"."""
    config_file = tmp_path / "calendar.conf"
    config_file.write_text(
        "base:\n"
        "  caldav_url: https://calendar.example.com/dav\n"
        "default:\n"
        "  inherits: base\n"
        "  caldav_user: bob\n")
    with patch('caldav.get_calendars', return_value=[]) as get_calendars:
        res = CliRunner().invoke(cli, ['-c', str(config_file), 'list-calendars'])
    assert [(c.kwargs.get('url'), c.kwargs.get('username')) for c in get_calendars.call_args_list] == [
        ('https://calendar.example.com/dav', 'bob')], res.output


def test_config_section_with_broken_inherits_is_skipped(tmp_path, caplog):
    """A section that inherits from a missing one is logged and skipped
    like any other broken section, not a traceback."""
    config_file = tmp_path / "calendar.conf"
    config_file.write_text(
        "broken:\n"
        "  inherits: nosuch\n"
        "zgood:\n"
        "  caldav_url: https://calendar.example.com/dav\n")
    with patch('caldav.get_calendars', return_value=[]) as get_calendars:
        res = CliRunner().invoke(cli, ['-c', str(config_file), '--config-section', '*', 'list-calendars'])
    assert isinstance(res.exception, (SystemExit, type(None))), res.exception
    assert any('nosuch' in r.getMessage() for r in caplog.records if r.levelname == 'ERROR')
    ## only the broken section is skipped, the one after it is still used
    assert [c.kwargs.get('url') for c in get_calendars.call_args_list] == [
        'https://calendar.example.com/dav'], res.output
    res = CliRunner().invoke(cli, ['-c', str(config_file), '--config-section', 'broken', '--raise-errors',
                                   'list-calendars'])
    assert isinstance(res.exception, ValueError), res.exception


def test_shared_search_path(tmp_path, monkeypatch):
    """Without -c, plann reads the file the shared search path finds, here
    ~/.config/pycal/calendar.yaml."""
    import sys
    config_file = tmp_path / ".config" / "pycal" / "calendar.yaml"
    config_file.parent.mkdir(parents=True)
    config_file.write_text(
        "default:\n"
        "  kind: caldav\n"
        "  url: https://calendar.example.com/dav\n"
        f"  password_command: ['{sys.executable}', '-c', \"print('s3cr3t')\"]\n")
    config_file.chmod(0o600)
    with patch('caldav.get_calendars', return_value=[]) as get_calendars:
        res = CliRunner().invoke(cli, ['list-calendars'])
    passwords = [c.kwargs.get('password') for c in get_calendars.call_args_list]
    assert 's3cr3t' in passwords, res.output


def test_new_config_file_goes_first_on_the_search_path(tmp_path, monkeypatch):
    from plann.config import resolve_config_file
    assert resolve_config_file(None) == str(tmp_path / ".config" / "pycal" / "calendar.yaml")
    assert resolve_config_file("~/my.conf") == str(tmp_path / "my.conf")


def test_missing_env_config_file_only_matters_when_read(monkeypatch):
    """A CALDAV_CONFIG_FILE naming a missing file does not block --help or
    --skip-config."""
    monkeypatch.setenv("CALDAV_CONFIG_FILE", "/nonexistent.invalid/calendar.conf")
    res = CliRunner().invoke(cli, ['list-calendars', '--help'])
    assert res.exit_code == 0, res.output
    with patch('caldav.get_calendars', return_value=[]):
        res = CliRunner().invoke(cli, ['--skip-config', '--caldav-url', 'http://example.invalid/', 'list-calendars'])
    assert 'does not exist' not in res.output, res.output
    res = CliRunner().invoke(cli, ['list-calendars'])
    assert 'does not exist' in res.output


def test_configure_writes_beside_a_read_only_system_file(tmp_path, monkeypatch):
    import calendaring_config.discovery

    from plann.config import resolve_config_file, writable_config_file
    etc = tmp_path / "etc"
    etc.mkdir()
    system_file = etc / "calendar.conf"
    system_file.write_text("{}")
    etc.chmod(0o555)
    try:
        monkeypatch.setattr(calendaring_config.discovery, "SYSTEM_PATHS", (system_file,))
        found = resolve_config_file(None)
        assert found == str(system_file)
        assert writable_config_file(None, found) == str(tmp_path / ".config" / "pycal" / "calendar.yaml")
        assert writable_config_file("~/my.conf", str(tmp_path / "my.conf")) == str(tmp_path / "my.conf")
    finally:
        etc.chmod(0o755)


def test_new_config_file_is_private(tmp_path, monkeypatch):
    import os
    import stat

    from plann.config import write_config_file
    old = os.umask(0o002)
    try:
        path = tmp_path / ".config" / "pycal" / "calendar.yaml"
        write_config_file({"default": {"caldav_pass": "x"}}, str(path))
    finally:
        os.umask(old)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


def test_list_json_and_ics_conflict():
    res = CliRunner().invoke(cli_mod.list, ['--ics', '--json'], obj={'objs': [_make_todo('a')]})
    assert res.exit_code != 0
    assert 'cannot be combined' in res.output


def test_list_json():
    import json
    res = CliRunner().invoke(cli_mod.list, ['--json'], obj={'objs': [_make_todo('a')]})
    assert res.exit_code == 0, res.output
    assert json.loads(res.output)[0] == 'vcalendar'


def test_add_set_repeatable_and_empty():
    """On add, --set-comment gives one COMMENT per value rather than a tuple
    repr, and an empty --set-<attr> adds nothing.
    https://github.com/pycalendar/plann/issues/66"""
    from caldav.lib.vcal import create_ical
    ctx = type('Ctx', (), {'obj': {}})()
    _process_set_args(ctx, {'set_comment': ('a', 'b'), 'set_contact': ('',),
                            'set_location': '', 'set_priority': '',
                            'set_categories': ('',), 'summary': 'x'})
    ical = create_ical(objtype='VTODO', **ctx.obj['set_args'])
    assert 'COMMENT:a\nCOMMENT:b\n' in ical
    for prop in ('CONTACT', 'LOCATION', 'PRIORITY', 'CATEGORIES'):
        assert f'\n{prop}' not in ical
    assert "('" not in ical


def test_add_set_empty_relation():
    """An empty --set-parent adds no relation on add"""
    ctx = type('Ctx', (), {'obj': {}})()
    _process_set_args(ctx, {'set_parent': ('',), 'set_child': ('c1',), 'summary': 'x'})
    assert 'parent' not in ctx.obj['set_args']
    assert ctx.obj['set_args']['child'] == ['c1']
