from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import click
import pytest
from caldav import Calendar, Event, Journal, Todo

from plann.lib import (
    _add_category,
    _add_comma_list,
    _adjust_ical_relations,
    _caldav_objclass,
    _complete,
    _component_type,
    _process_set_arg,
    _procrastinate,
    _RelativeCache,
    _set_something,
    _split_vcal,
    _summary,
    add_time_tracking,
    add_time_tracking_timew,
)
from plann.timespec import _ensure_ts

utc=timezone.utc
todo = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Example Corp.//CalDAV Client//EN
BEGIN:VTODO
UID:19970901T130000Z-123404@host.com
DTSTAMP:19970901T130000Z
DTSTART:19970415T133000Z
DUE:19970416T045959Z
SUMMARY:Fix a party
DESCRIPTION:Buy some food and drinks, clean up the place, hang up some baloons
PRIORITY:2
STATUS:NEEDS-ACTION
END:VTODO
END:VCALENDAR"""

## find_calendars also tested in test_functional.py

class TestFindCalendars:
    """The heavy lifting (connection parameter extraction, URL resolution
    from features, calendar lookup) is delegated to the caldav library -
    these tests only verify the plann-side glue."""

    ## auto-connect hints instead of a caldav_url - the caldav library
    ## resolves the URL from these.  (A dict rather than a profile name like
    ## "ecloud" to keep the test independent of compatibility_hints, and a
    ## username without @ to avoid triggering RFC6764 network discovery)
    features = {'auto-connect.url': {'domain': 'calendar.example.com', 'scheme': 'https', 'basepath': '/dav'}}

    def _find_calendars(self, args):
        class FakeCalendar:
            pass
        from plann.lib import find_calendars
        with patch('caldav.davclient.DAVClient.principal') as principal:
            cal = FakeCalendar()
            principal.return_value.calendars.return_value = [cal]
            principal.return_value.get_calendars.return_value = [cal]
            return find_calendars(args, raise_errors=True), cal

    def test_explicit_url(self):
        calendars, cal = self._find_calendars({
            'caldav_url': 'https://calendar.example.com/dav',
            'caldav_user': 'user', 'caldav_pass': 'hunter2'})
        assert calendars == [cal]

    def test_features_without_url(self):
        """A config section without caldav_url should work when the URL can
        be derived from the features (auto-connect.url hints)."""
        calendars, cal = self._find_calendars({
            'caldav_user': 'user', 'caldav_pass': 'hunter2',
            'features': self.features})
        assert calendars == [cal]

    def test_password_command(self, tmp_path):
        """caldav runs a password_command only with the config file it came
        from, so plann has to pass that file along."""
        import sys
        config_file = tmp_path / "calendar.conf"
        config_file.write_text("")
        config_file.chmod(0o600)
        section = {'caldav_url': 'https://calendar.example.com/dav',
                   'caldav_password_command': [sys.executable, '-c', "print('s3cr3t')"]}
        from plann.lib import find_calendars
        with patch('caldav.get_calendars', return_value=[]) as get_calendars:
            find_calendars(section, raise_errors=True, config_file=str(config_file))
        assert get_calendars.call_args.kwargs['password'] == 's3cr3t'

    def test_failing_password_command(self, tmp_path, caplog):
        """A failing command is reported, and only stops discovery under
        --raise-errors."""
        import sys

        import pytest
        config_file = tmp_path / "calendar.conf"
        config_file.write_text("")
        config_file.chmod(0o600)
        section = {'caldav_url': 'https://calendar.example.com/dav',
                   'caldav_password_command': [sys.executable, '-c', 'raise SystemExit(3)']}
        from plann.lib import find_calendars
        assert find_calendars(section, raise_errors=False, config_file=str(config_file),
                              section_name='work') == []
        assert 'section work exited with status 3' in caplog.text
        with pytest.raises(ValueError, match='status 3'):
            find_calendars(section, raise_errors=True, config_file=str(config_file))

    def test_no_connection_params(self):
        calendars, cal = self._find_calendars({})
        assert calendars == []

    def test_extra_config(self):
        """The extra_config section key (used i.a. for the time tracking
        integration, cf. add_time_tracking) should be attached to all
        calendars found, defaulting to an empty dict."""
        class FakeCalendar:
            pass
        from plann.lib import find_calendars
        with patch('caldav.davclient.DAVClient.principal') as principal:
            cal = FakeCalendar()
            principal.return_value.calendars.return_value = [cal]
            principal.return_value.get_calendars.return_value = [cal]
            calendars = find_calendars({
                'caldav_url': 'https://calendar.example.com/dav',
                'extra_config': {'time_tracking': ['timew']}},
                raise_errors=True)
            assert calendars == [cal]
            assert cal.extra_config == {'time_tracking': ['timew']}

            calendars = find_calendars(
                {'caldav_url': 'https://calendar.example.com/dav'},
                raise_errors=True)
            assert calendars[0].extra_config == {}

def test_summary():
    t = Todo()
    t.data = todo
    assert(_summary(t) == "Fix a party")
    assert(_summary(t.icalendar_component) == "Fix a party")
    t.icalendar_component.pop('SUMMARY')
    assert(_summary(t) == "Buy some food and drinks, clean up the place, hang up some baloons")
    t.icalendar_component.pop('DESCRIPTION')
    assert(_summary(t) == "19970901T130000Z-123404@host.com")

def test_component_type():
    from caldav import Event, Journal
    t = Todo()
    t.data = todo
    assert _component_type(t) == 'VTODO'
    assert _component_type(t.icalendar_component) == 'VTODO'

    ## a description text that mentions BEGIN:VEVENT must not be misclassified
    t.icalendar_component['DESCRIPTION'] = 'paste this BEGIN:VEVENT into the calendar'
    assert _component_type(t) == 'VTODO'

    assert _caldav_objclass(todo) is Todo
    assert _caldav_objclass(t.data) is Todo
    event_ical = todo.replace('VTODO', 'VEVENT').replace('DUE:19970416T045959Z\n', '')
    assert _caldav_objclass(event_ical) is Event
    journal_ical = todo.replace('VTODO', 'VJOURNAL').replace('DUE:19970416T045959Z\n', '')
    assert _caldav_objclass(journal_ical) is Journal
    ## add ical also accepts a bare component without the VCALENDAR wrapper
    bare_todo = todo[todo.index('BEGIN:VTODO'):todo.index('END:VCALENDAR')]
    assert _caldav_objclass(bare_todo) is Todo

@pytest.mark.parametrize("method", [add_time_tracking_timew, add_time_tracking])
@patch("plann.lib.subprocess.run")
def test_add_time_tracking_timew(mock_run, method):
    ts1 = datetime(2020, 2, 20, 20, 2)
    ts2 = datetime(2020, 2, 20, 20, 20)
    obj = Todo()
    obj.data = todo
    obj.parent=Calendar()
    ## "timewarrior" as in the config file documentation - "timew" and
    ## "Timewarrior" should also be accepted
    obj.parent.extra_config={'time_tracking': ['timewarrior']}

    method(obj, ts1, ts2)

    mock_run.assert_called_once()
    cmd_arr = mock_run.mock_calls[0].args[0]
    assert cmd_arr[0:5] == ['timew', 'track', '2020-02-20T20:02', '-', '2020-02-20T20:20']


def test_list_separator():
    """_list joins output with newlines by default, but the separator
    should be configurable."""
    from plann.lib import _list
    with patch('plann.lib.click.echo_via_pager') as pager:
        _list(['a', 'b', 'c'])
        pager.assert_called_once_with('a\nb\nc')
    with patch('plann.lib.click.echo_via_pager') as pager:
        _list(['a', 'b', 'c'], separator=' | ')
        pager.assert_called_once_with('a | b | c')


def test_interactive_edit_start():
    """The interactive 'start' command kicks off time tracking and then
    re-prompts, so a follow-up command can be given for the same task."""
    from plann.interactive import _interactive_edit
    obj = Todo()
    obj.data = todo
    prompts = iter(['start', 'ignore'])
    with patch('plann.interactive.add_time_tracking') as att:
        with patch.object(obj, 'save'):
            with patch('click.echo'):
                with patch('click.prompt', side_effect=lambda *a, **k: next(prompts)) as prompt:
                    _interactive_edit(obj)
    att.assert_called_once_with(obj)
    assert prompt.call_count == 2


def _comma_list_set(obj, prop):
    """Read a comma-list property (CATEGORIES single-line vCategory, or
    RESOURCES multi-line list) back as a set of strings."""
    val = obj.icalendar_component.get(prop)
    if val is None:
        return set()
    if hasattr(val, 'cats'):
        return {str(x) for x in val.cats}
    if isinstance(val, list):
        return {str(x) for x in val}
    return {str(val)}


def test_add_set_category():
    t = Todo()
    t.data = todo
    _add_category(t, 'foo')
    assert 'CATEGORIES:foo' in t.data
    assert _comma_list_set(t, 'CATEGORIES') == {'foo'}
    _add_category(t, 'bar')
    assert _comma_list_set(t, 'CATEGORIES') == {'foo', 'bar'}
    ## singular "category" appends ...
    _set_something(t, 'category', 'zoo')
    assert _comma_list_set(t, 'CATEGORIES') == {'foo', 'bar', 'zoo'}
    ## ... while plural "categories" replaces (and splits on comma)
    _set_something(t, 'categories', 'zoo,bar')
    assert _comma_list_set(t, 'CATEGORIES') == {'zoo', 'bar'}


def test_set_dtend_on_event():
    """edit --set-dtend on an event moves it, keeping its duration.
    Event.set_dtend takes no check_dependent argument (that is a
    VTODO-only concept), so passing one crashed with a TypeError."""
    e = Event()
    e.data = todo.replace('VTODO', 'VEVENT').replace('DUE:', 'DTEND:')
    _set_something(e, 'dtend', datetime(1997, 4, 20, 4, 59, 59, tzinfo=utc))
    comp = e.icalendar_component
    assert comp['DTEND'].dt == datetime(1997, 4, 20, 4, 59, 59, tzinfo=utc)
    assert comp['DTSTART'].dt == datetime(1997, 4, 19, 13, 30, tzinfo=utc)


@pytest.mark.parametrize("objclass, comp_name, arg", [
    (Todo, 'VTODO', 'dtend'),
    (Event, 'VEVENT', 'due'),
    (Journal, 'VJOURNAL', 'due'),
    (Journal, 'VJOURNAL', 'dtend'),
])
def test_set_end_on_wrong_component(objclass, comp_name, arg):
    """A task ends with DUE, an event with DTEND, and a journal has
    neither: the wrong one is a usage error naming the right one,
    not an AttributeError."""
    obj = objclass()
    obj.data = todo.replace('VTODO', comp_name).replace('DUE:19970416T045959Z\n', '')
    with pytest.raises(click.UsageError, match=comp_name):
        _set_something(obj, arg, datetime(1997, 4, 20, tzinfo=utc))


def test_add_set_resources():
    """RESOURCES is the other RFC 5545 comma-list property and should behave
    like CATEGORIES: append via _add_comma_list, replace via plural set."""
    t = Todo()
    t.data = todo
    _add_comma_list(t, 'resources', ['Projector'])
    _add_comma_list(t, 'resources', ['Easel', 'Screen'])
    assert _comma_list_set(t, 'RESOURCES') == {'Projector', 'Easel', 'Screen'}
    ## plural "resources" replaces
    _set_something(t, 'resources', ['Whiteboard'])
    assert _comma_list_set(t, 'RESOURCES') == {'Whiteboard'}


@pytest.mark.parametrize("lines, prop, expected", [
    ## icalendar returns a list of vCategory when CATEGORIES appears twice
    ("CATEGORIES:a,b\nCATEGORIES:c\n", 'categories', {'a', 'b', 'c', 'x'}),
    ## ... and a single comma-joined vText for RESOURCES
    ("RESOURCES:a,b\n", 'resources', {'a', 'b', 'x'}),
])
def test_add_comma_list_keeps_existing_values(lines, prop, expected):
    t = Todo()
    t.data = todo.replace('END:VTODO', lines + 'END:VTODO')
    _add_comma_list(t, prop, ['x'])
    assert _comma_list_set(t, prop.upper()) == expected


def test_process_set_arg_comma_list():
    """Plural forms split a lone comma value; singular forms keep it literal.
    Resources must get the same treatment as categories (previously it did not
    split)."""
    ## plural: comma-split
    assert _process_set_arg('categories', ('a,b',), keep_category=True) == {'categories': ['a', 'b']}
    assert _process_set_arg('resources', ('a,b',), keep_category=True) == {'resources': ['a', 'b']}
    ## singular: comma kept literal (one token)
    assert _process_set_arg('category', ('a,b',), keep_category=True) == {'category': ['a,b']}
    ## without keep_category, the singular alias is canonicalised to plural
    ## (replace semantics, used by the create path -> save_todo(categories=...))
    assert _process_set_arg('category', ('a,b',), keep_category=False) == {'categories': ['a,b']}

## _hasreltype is skipped as for now (too small and only used in _procrastinate)

## _procrastinate is quite complex because of the relationship handling.
## With the defaults, the only "functional" stuff it's doing is to call
## obj.set_due, which can easily be mocked up.
def test_procrastinate_without_relations():
    t = Todo()
    t.data = todo
    with patch.object(t, 'save'):
        with patch.object(t, 'set_due', return_value=None) as set_due_mocked:
            ## procrasting an overdue task should always end up with a future due
            _procrastinate([t], '10d')
            assert(set_due_mocked.call_count == 1)
            timearg = set_due_mocked.call_args[0][0]
            assert(timearg.astimezone(utc) <=
                   datetime.now().astimezone(utc)+timedelta(days=10))
            assert(timearg.astimezone(utc) >
                   datetime.now().astimezone(utc)+timedelta(days=9, hours=23, minutes=59))

            ## In 2033, surely plann must be obsoleted by AI-tools, let's add 20 years to that to be sure
            future = datetime(2053, 1, 1, 12, 0, 0).astimezone(utc)
            t.icalendar_component.pop('DUE')
            t.icalendar_component.add('DUE', future)
            _procrastinate([t], '10d')
            assert(set_due_mocked.call_count == 2)
            timearg = set_due_mocked.call_args[0][0]
            assert(timearg.astimezone(utc) == future+timedelta(days=10))

def _todo(uid, priority=5, related_to=None):
    t = Todo()
    t.data = todo.replace('19970901T130000Z-123404@host.com', uid).replace('PRIORITY:2', f'PRIORITY:{priority}')
    if related_to:
        t.icalendar_component.add('RELATED-TO', related_to, parameters={'RELTYPE': 'PARENT'})
    return t

def test_procrastinate_parent_postponed_by_child():
    """A parent auto-postponed together with its child is fetched
    through get_relatives, i.e. as a separate object.  When the stale
    copy of the parent comes up later in the list, it should not be
    postponed (and saved) once more - the server would refuse the
    stale copy, and without the precondition it would get postponed
    twice."""
    parent_fresh = _todo('parent')
    parent_stale = _todo('parent')
    child = _todo('child', related_to='parent')
    with patch.object(child, 'save'), \
         patch.object(child, 'set_due', side_effect=[parent_fresh, None]), \
         patch.object(parent_fresh, 'save') as fresh_save, \
         patch.object(parent_fresh, 'set_due', return_value=None), \
         patch.object(parent_stale, 'save') as stale_save, \
         patch.object(parent_stale, 'set_due', return_value=None) as stale_set_due:
        postponed = set()
        _procrastinate([child], '10d', check_dependent='interactive', err_callback=lambda x: None, postponed=postponed)
        assert fresh_save.call_count == 1
        ## another call, as from _dismiss_panic, sharing the set
        _procrastinate([parent_stale], '10d', check_dependent='interactive', err_callback=lambda x: None, postponed=postponed)
        assert stale_set_due.call_count == 0
        assert stale_save.call_count == 0

def test_procrastinate_parent_postponed_again_by_child():
    """A parent already postponed still has to move when a child
    needs more time"""
    parent_fresh = _todo('parent')
    child = _todo('child', related_to='parent')
    with patch.object(child, 'save'), \
         patch.object(child, 'set_due', side_effect=[parent_fresh, None]), \
         patch.object(parent_fresh, 'save') as fresh_save, \
         patch.object(parent_fresh, 'set_due', return_value=None):
        postponed = {'parent'}
        _procrastinate([child], '10d', check_dependent='interactive', err_callback=lambda x: None, postponed=postponed)
        assert fresh_save.call_count == 1
        assert postponed == {'parent', 'child'}

def test_procrastinate_parent_postponed_by_child_same_list():
    """As above, in one call with the default set, and the skip is
    reported"""
    parent_fresh = _todo('parent')
    parent_stale = _todo('parent')
    child = _todo('child', related_to='parent')
    msgs = []
    with patch.object(child, 'save'), \
         patch.object(child, 'set_due', side_effect=[parent_fresh, None]), \
         patch.object(parent_fresh, 'save'), \
         patch.object(parent_fresh, 'set_due', return_value=None), \
         patch.object(parent_stale, 'save') as stale_save:
        _procrastinate([child, parent_stale], '10d', check_dependent='interactive', err_callback=msgs.append)
        assert stale_save.call_count == 0
        assert any('already postponed' in m for m in msgs)

def _real_loads(load):
    ## icalendar_component calls load(only_if_unloaded=True)
    return [c for c in load.call_args_list if not c.kwargs.get('only_if_unloaded')]

@pytest.mark.parametrize('err', ['ScheduleTagMismatchError', 'ETagMismatchError'])
def test_procrastinate_reloads_on_precondition_failure(err):
    """A task changed on the server since it was read is reloaded and
    postponed from what the server has"""
    from caldav.lib import error
    t = _todo('changed')
    def load(*args, **kwargs):
        if not kwargs.get('only_if_unloaded'):
            t.data = t.data.replace('DUE:19970416T045959Z', 'DUE:20530101T120000Z')
    with patch.object(t, 'save', side_effect=[getattr(error, err)(), None]) as save, \
         patch.object(t, 'load', side_effect=load) as load_mock, \
         patch.object(t, 'set_due', return_value=None) as set_due:
        _procrastinate([t], '10d', err_callback=lambda x: None)
        assert len(_real_loads(load_mock)) == 1
        assert save.call_count == 2
        assert set_due.call_count == 2
        ## from the reloaded due, not the stale one
        assert set_due.call_args[0][0].astimezone(utc) == datetime(2053, 1, 11, 12, tzinfo=utc)

def test_procrastinate_precondition_failure_twice():
    """A 412 that persists after reloading is reported, not retried
    forever"""
    from caldav.lib import error
    t = _todo('changed')
    msgs = []
    with patch.object(t, 'save', side_effect=error.ScheduleTagMismatchError()) as save, \
         patch.object(t, 'load') as load, \
         patch.object(t, 'set_due', return_value=None):
        _procrastinate([t], '10d', err_callback=msgs.append)
        assert len(_real_loads(load)) == 1
        assert save.call_count == 2
        assert any('could not' in m for m in msgs)

def test_procrastinate_uid_conflict_not_retried():
    from caldav.lib import error
    t = _todo('changed')
    with patch.object(t, 'save', side_effect=error.UidConflictScheduleTagMismatchError()), \
         patch.object(t, 'load') as load, \
         patch.object(t, 'set_due', return_value=None):
        with pytest.raises(error.UidConflictError):
            _procrastinate([t], '10d', err_callback=lambda x: None)
        assert _real_loads(load) == []

def test_procrastinate_deleted_meanwhile():
    """A task deleted on the server since it was read is skipped"""
    from caldav.lib import error
    t = _todo('gone')
    msgs = []
    def load(*args, **kwargs):
        if not kwargs.get('only_if_unloaded'):
            raise error.NotFoundError()
    with patch.object(t, 'save', side_effect=error.ETagMismatchError()), \
         patch.object(t, 'load', side_effect=load), \
         patch.object(t, 'set_due', return_value=None):
        _procrastinate([t], '10d', err_callback=msgs.append)
        assert any('deleted' in m for m in msgs)

def test_procrastinate_put_error_continues():
    """A task the server refuses to store (here 423 Locked, from a
    git-backed Xandikos busy with another write) is reported, and the
    rest of the list is still postponed"""
    from caldav.lib import error
    a = _todo('a')
    b = _todo('b')
    msgs = []
    postponed = set()
    with patch.object(a, 'save', side_effect=error.PutError("423 Locked")), \
         patch.object(a, 'set_due', return_value=None), \
         patch.object(b, 'save') as b_save, patch.object(b, 'set_due', return_value=None):
        _procrastinate([a, b], '10d', err_callback=msgs.append, postponed=postponed)
        assert b_save.call_count == 1
        assert any('could not be saved' in m and '423' in m for m in msgs)
        assert postponed == {'b'}

def test_procrastinate_parent_put_error():
    """When the parent the child needs moved cannot be saved, the
    child is reported as not postponed, and not retried over and over"""
    from caldav.lib import error
    parent = _todo('parent')
    child = _todo('child', related_to='parent')
    msgs = []
    with patch.object(child, 'set_due', return_value=parent) as child_set_due, \
         patch.object(child, 'save') as child_save, \
         patch.object(parent, 'save', side_effect=error.PutError("423 Locked")) as parent_save, \
         patch.object(parent, 'set_due', return_value=None):
        _procrastinate([child], '10d', check_dependent='interactive', err_callback=msgs.append)
        assert parent_save.call_count == 1
        assert child_set_due.call_count == 1
        assert child_save.call_count == 0
        assert any('not postponed, as the parent could not be saved' in m for m in msgs)

def test_procrastinate_put_error_after_reload():
    """A PutError on the save after reloading is reported, too"""
    from caldav.lib import error
    t = _todo('changed')
    msgs = []
    with patch.object(t, 'save', side_effect=[error.ETagMismatchError(), error.PutError("423 Locked")]) as save, \
         patch.object(t, 'load'), \
         patch.object(t, 'set_due', return_value=None):
        _procrastinate([t], '10d', err_callback=msgs.append)
        assert save.call_count == 2
        assert any('could not be saved' in m for m in msgs)

def test_procrastinate_without_uid():
    """Tasks without a UID are not taken for one another"""
    a = _todo('a')
    b = _todo('b')
    for t in (a, b):
        t.icalendar_component.pop('UID')
    with patch.object(a, 'save'), patch.object(a, 'set_due', return_value=None), \
         patch.object(b, 'save') as b_save, patch.object(b, 'set_due', return_value=None):
        _procrastinate([a, b], '10d')
        assert b_save.call_count == 1

def test_adjust_ical_relations():
    t = Todo()
    t.data = todo

    ## populate some children and parents, series A and B, serial 0 and 2:
    for reltype in ['CHILD', 'PARENT']:
        for series in ('A', 'B'):
            for num in (0,2):
                t.icalendar_component.add('RELATED-TO', f"{reltype}-{series}{num}", parameters={'RELTYPE': reltype})
    ical_data1 = t.data

    ## This should keep all the parents, add all missing A-children, and remove all B-children
    assert not _adjust_ical_relations(t, {})
    assert(t.data == ical_data1)
    _adjust_ical_relations(t, {'CHILD': {'CHILD-A0', 'CHILD-A1', 'CHILD-A2'}}) is True
    assert(t.data != ical_data1)

    rels = t.get_relatives(reltypes={'CHILD'}, fetch_objects=False)

    assert(rels['CHILD'] == {'CHILD-A0', 'CHILD-A1', 'CHILD-A2'})

    ## CHILD should be the only key now
    rels.pop('CHILD')
    assert not rels

    rels = t.get_relatives(fetch_objects=False)
    ## should return both parents and children
    ## parent list should be unchanged
    assert(rels['PARENT'] == {'PARENT-A0', 'PARENT-A2', 'PARENT-B0', 'PARENT-B2'})
    assert(rels['CHILD'] == {'CHILD-A0', 'CHILD-A1', 'CHILD-A2'})

def _one_vcal(uid):
    return (
        "BEGIN:VCALENDAR\n"
        "VERSION:2.0\n"
        "PRODID:-//Example Corp.//CalDAV Client//EN\n"
        "BEGIN:VEVENT\n"
        f"UID:{uid}\n"
        f"SUMMARY:event {uid}\n"
        "DTSTART:20250101T100000Z\n"
        "END:VEVENT\n"
        "END:VCALENDAR"
    )


def test_split_vcals():
    """Multiple concatenated VCALENDAR streams are split into one entry each."""
    from icalendar import Calendar

    from plann.lib import _split_vcals

    joined = _one_vcal("a") + "\n" + _one_vcal("b") + "\n" + _one_vcal("c")
    output = _split_vcals(joined)
    assert len(output) == 3
    ## each piece must round-trip as a standalone single-event VCALENDAR
    uids = []
    for piece in output:
        cal = Calendar.from_ical(piece)
        events = [c for c in cal.subcomponents if c.name == 'VEVENT']
        assert len(events) == 1
        uids.append(str(events[0]['UID']))
    assert uids == ['a', 'b', 'c']


def test_split_vcals_crlf():
    """CRLF line endings (RFC 5545 canonical) must split too - the previous
    hand-rolled LF-only scanner silently returned nothing (code review C11)."""
    from plann.lib import _split_vcals

    joined = (_one_vcal("a") + "\n" + _one_vcal("b")).replace("\n", "\r\n")
    assert len(_split_vcals(joined)) == 2


def test_split_vcal():
    ## This VCALENDAR contains three events, but only two separate
    ## event components as one of the events is a recurrence object.
    ## According to the CalDAV standard it should be wrapped in two VCALENDAR
    input = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//eome//prodid//en_DK
BEGIN:VTIMEZONE
TZID:Europe/Oslo
X-LIC-LOCATION:Europe/Oslo
BEGIN:STANDARD
TZOFFSETFROM:+0200
TZOFFSETTO:+0100
TZNAME:CET
DTSTART:20251026T030000
RRULE:FREQ=YEARLY;BYMONTH=10;BYDAY=-1SU
END:STANDARD
BEGIN:DAYLIGHT
TZOFFSETFROM:+0100
TZOFFSETTO:+0200
TZNAME:CEST
DTSTART:20250330T020000
RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=-1SU
END:DAYLIGHT
END:VTIMEZONE
BEGIN:VEVENT
UID:2025-09-27-189a6563aa65236c@techtalks.com
SUMMARY:Varnish - the world's fastest web cache
DTSTART:20250927T103000Z
DTEND:20250927T110000Z
DESCRIPTION: A talk about Varnish
LOCATION:Room 1: Dubulti 2
END:VEVENT
BEGIN:VEVENT
SUMMARY:recurrence with attendee one single item
DTSTART;TZID=Europe/Zurich:20240101T090000
DTEND;TZID=Europe/Zurich:20240101T180000
UID:test1
DESCRIPTION:this is the recurrent series
TRANSP:OPAQUE
RRULE:FREQ=WEEKLY;BYDAY=TU,WE,TH
END:VEVENT
BEGIN:VEVENT
SUMMARY:single item
DTSTART;TZID=Europe/Zurich:20240605T090000
DTEND;TZID=Europe/Zurich:20240605T170000
UID:test1
DESCRIPTION:this is the single item assigning a attendee to just one event
ATTENDEE:foo.bar@corge.baz
RECURRENCE-ID:20240605T070000Z
END:VEVENT
END:VCALENDAR
"""
    output = _split_vcal(input)
    assert(len(output) == 2)


def test_warn_orphaned_recurrence_id(caplog):
    """A UID group holding only RECURRENCE-ID overrides has lost its master
    event - typically deleted by the originating calendar application without
    cleaning up the overrides.  `add ical` imports it, but says so."""
    from plann.lib import _warn_orphaned_overrides
    orphan = todo.replace(
        'UID:19970901T130000Z-123404@host.com',
        'UID:orphan-uid@host.com\nRECURRENCE-ID:19970415T133000Z')
    with caplog.at_level('WARNING'):
        _warn_orphaned_overrides(orphan)
    assert 'orphan-uid@host.com' in caplog.text

    ## several concatenated VCALENDARs are checked one by one
    caplog.clear()
    with caplog.at_level('WARNING'):
        _warn_orphaned_overrides(todo + '\n' + orphan)
    assert 'orphan-uid@host.com' in caplog.text
    assert '19970901T130000Z-123404@host.com' not in caplog.text

    ## a normal object must not warn
    caplog.clear()
    with caplog.at_level('WARNING'):
        _warn_orphaned_overrides(todo)
    assert caplog.text == ''


def test_split_vcal_does_not_warn(caplog):
    """The warning belongs to the import path only - `edit --interactive-ical`
    splits the very same data and imports nothing."""
    orphan = todo.replace(
        'UID:19970901T130000Z-123404@host.com',
        'UID:orphan-uid@host.com\nRECURRENCE-ID:19970415T133000Z')
    with caplog.at_level('WARNING'):
        _split_vcal(orphan)
    assert caplog.text == ''


def test_split_vcal_yields_ical_strings():
    """`add ical` feeds every element of _split_vcal() straight into
    _caldav_objclass(), which parses text - so _split_vcal must yield ical
    strings, exactly as _split_vcals() does for the multi-VCALENDAR case.

    Yielding icalendar.Calendar objects instead made the ordinary
    single-VCALENDAR `plann add ical` abort with
    `ValueError: Expected StringType with content lines`."""
    parts = list(_split_vcal(todo))
    assert len(parts) == 1
    for part in parts:
        assert isinstance(part, str), f"expected ical text, got {type(part).__name__}"
        ## and the component type must survive the round-trip
        assert _caldav_objclass(part) is Todo


class _FakeCalendar:
    """A minimal in-memory calendar that counts get_object_by_uid lookups, so
    tests can assert how many server round-trips a traversal would issue."""
    def __init__(self):
        import collections
        self.objs = {}
        self.fetch_counts = collections.Counter()
        self.url = "http://cal.example/"

    def add(self, todo):
        todo.parent = self
        self.objs[str(todo.icalendar_component['UID'])] = todo

    def get_object_by_uid(self, uid):
        import caldav
        uid = str(uid)
        self.fetch_counts[uid] += 1
        if uid not in self.objs:
            raise caldav.error.NotFoundError(uid)
        return self.objs[uid]

    def get_display_name(self):
        return "Fake"


def _todo_with_rels(uid, rels):
    """Build a Todo with the given (reltype, target_uid) RELATED-TO links."""
    rel_lines = "".join(f"RELATED-TO;RELTYPE={rt}:{target}\n" for rt, target in rels)
    obj = Todo()
    obj.data = (
        "BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//Example Corp.//CalDAV Client//EN\n"
        "BEGIN:VTODO\n"
        f"UID:{uid}\n"
        f"SUMMARY:task {uid}\n"
        f"{rel_lines}"
        "END:VTODO\nEND:VCALENDAR"
    )
    return obj


def test_list_top_down_caches_relative_fetches():
    """A hierarchical `list --top-down` must not re-fetch the same task from
    the server once per graph edge - each related object is fetched at most
    once per traversal (code review E3)."""
    from plann.lib import _list

    cal = _FakeCalendar()
    ## parent p with two children c1, c2 (bidirectionally linked)
    p = _todo_with_rels('p', [('CHILD', 'c1'), ('CHILD', 'c2')])
    c1 = _todo_with_rels('c1', [('PARENT', 'p')])
    c2 = _todo_with_rels('c2', [('PARENT', 'p')])
    for obj in (p, c1, c2):
        cal.add(obj)

    with patch('plann.lib.click.echo_via_pager'):
        _list([c1, c2], top_down=True)

    ## without caching, p is fetched once per child (and more via recursion)
    assert cal.fetch_counts['p'] == 1, dict(cal.fetch_counts)
    assert all(count <= 1 for count in cal.fetch_counts.values()), dict(cal.fetch_counts)


def test_procrastinate_has_no_breakpoint():
    """A stray breakpoint() drops the user into pdb (or appears to hang when
    there is no tty).  Code review item #13 - the recursive postpone-parent
    path in _procrastinate had one guarded by an inspect.stack() depth check,
    which is reachable from `interactive check-due` / `dismiss-panic`."""
    import inspect as _inspect

    source = _inspect.getsource(_procrastinate)
    assert 'breakpoint()' not in source
    assert 'inspect.stack()' not in source


## RFC 5545 allows CATEGORIES more than once; icalendar then returns a list.
## https://github.com/pycalendar/plann/issues/71
todo_multicats = todo.replace('STATUS:NEEDS-ACTION\n', 'STATUS:NEEDS-ACTION\nCATEGORIES:\nCATEGORIES:foo\nCATEGORIES:bar,baz\n')

def test_categories_in_use_multiple_lines():
    from plann.commands import _categories_in_use
    obj = Todo(data=todo_multicats)
    assert _categories_in_use([obj]) == {'foo', 'bar', 'baz'}

@patch("plann.lib.subprocess.run")
def test_add_time_tracking_timew_multiple_category_lines(mock_run):
    obj = Todo(data=todo_multicats)
    obj.parent = Calendar()
    obj.parent.extra_config = {'time_tracking': ['timewarrior']}
    add_time_tracking_timew(obj, datetime(2020, 2, 20, 20, 2), datetime(2020, 2, 20, 20, 20))
    cmd_arr = mock_run.mock_calls[0].args[0]
    assert [x for x in cmd_arr if x.startswith('category:')] == ['category:foo', 'category:bar', 'category:baz']

def _todo_with_uid(uid, status='NEEDS-ACTION'):
    t = Todo()
    t.data = todo.replace('19970901T130000Z-123404@host.com', uid).replace('STATUS:NEEDS-ACTION', f'STATUS:{status}').replace('SUMMARY:Fix a party', f'SUMMARY:task {uid}')
    return t

def test_complete_also_completes_pending_children():
    """Completing a parent means the children are done too - they are
    auto-completed (grandchildren included) before the parent, with a
    warning for each"""
    parent = _todo_with_uid('parent')
    child = _todo_with_uid('child')
    grandchild = _todo_with_uid('grandchild')
    done_child = _todo_with_uid('done_child', status='COMPLETED')
    children = {'parent': [child, done_child], 'child': [grandchild]}
    def relships(obj, reltype_wanted=None, cache=None):
        assert reltype_wanted == 'CHILD'
        return {'CHILD': children.get(str(obj.icalendar_component['UID']), [])}
    order = []
    def complete(self, **kwargs):
        order.append(str(self.icalendar_component['UID']))
        self._complete_ical(completion_timestamp=datetime.now(utc))
    warnings = []
    with patch('plann.lib._relships_by_type', side_effect=relships), \
         patch.object(Todo, 'complete', complete):
        _complete(parent, err_callback=warnings.append)
    assert order == ['grandchild', 'child', 'parent']
    assert warnings == ["Completing child task 'task child' of 'task parent'",
                        "Completing child task 'task grandchild' of 'task child'"]

def test_complete_survives_relation_cycles():
    a = _todo_with_uid('a')
    b = _todo_with_uid('b')
    children = {'a': [b], 'b': [a]}
    def relships(obj, reltype_wanted=None, cache=None):
        return {'CHILD': children[str(obj.icalendar_component['UID'])]}
    with patch('plann.lib._relships_by_type', side_effect=relships), \
         patch.object(Todo, 'save'), patch.object(Todo, 'load'):
        _complete(a, err_callback=lambda x: None)
    assert a.icalendar_component['STATUS'] == 'COMPLETED'
    assert b.icalendar_component['STATUS'] == 'COMPLETED'

def test_complete_selection_with_parent_and_child_completes_child_once():
    """`select ... edit --complete` may hold both a parent and its child.
    The child must be completed once - a recurring child is pending again
    after completion, and would otherwise advance twice - and on the
    selected object itself, so that saving the selection afterwards does
    not write a stale copy back"""
    parent = _todo_with_uid('parent')
    child = _todo_with_uid('child')
    cache = _RelativeCache()
    cache.add_objects([parent, child])
    def relships(obj, reltype_wanted=None, cache=None):
        if str(obj.icalendar_component['UID']) != 'parent':
            return {'CHILD': []}
        return {'CHILD': [cache.get_object(obj.parent, 'child')]}
    completed = []
    def complete(self, **kwargs):
        ## like a recurring task moved on to its next occurrence: still pending
        completed.append(self)
    seen = set()
    with patch('plann.lib._relships_by_type', side_effect=relships), \
         patch.object(Todo, 'complete', complete):
        for obj in (parent, child):
            _complete(obj, err_callback=lambda x: None, cache=cache, _seen=seen)
    assert completed == [child, parent]
    assert completed[0] is child

def test_complete_explicit_non_pending_task_warns():
    """caldav cannot complete a task that is not pending, e.g. a
    cancelled one; it is left alone, but not silently"""
    cancelled = _todo_with_uid('cancelled', status='CANCELLED')
    warnings = []
    with patch('plann.lib._relships_by_type', return_value={}), \
         patch.object(Todo, 'save'), patch.object(Todo, 'load'):
        _complete(cancelled, err_callback=warnings.append)
    assert cancelled.icalendar_component['STATUS'] == 'CANCELLED'
    assert warnings == ["Not completing 'task cancelled': STATUS is CANCELLED"]

def test_complete_skips_child_with_non_standard_status():
    """A child with a STATUS outside the RFC is left alone, with a
    warning, rather than crashing halfway through the tree"""
    parent = _todo_with_uid('parent')
    odd = _todo_with_uid('odd', status='WAITING')
    def relships(obj, reltype_wanted=None, cache=None):
        return {'CHILD': [odd] if obj is parent else []}
    warnings = []
    with patch('plann.lib._relships_by_type', side_effect=relships), \
         patch.object(Todo, 'save'), patch.object(Todo, 'load'):
        _complete(parent, err_callback=warnings.append)
    assert parent.icalendar_component['STATUS'] == 'COMPLETED'
    assert odd.icalendar_component['STATUS'] == 'WAITING'
    assert len(warnings) == 1 and 'task odd' in warnings[0]

def test_complete_task_with_non_standard_status_warns():
    """A selected task with a STATUS outside the RFC gets a warning, not
    a crash after its children were completed"""
    odd = _todo_with_uid('odd', status='WAITING')
    child = _todo_with_uid('child')
    def relships(obj, reltype_wanted=None, cache=None):
        return {'CHILD': [child] if obj is odd else []}
    warnings = []
    with patch('plann.lib._relships_by_type', side_effect=relships), \
         patch.object(Todo, 'save'), patch.object(Todo, 'load'):
        _complete(odd, err_callback=warnings.append)
    assert odd.icalendar_component['STATUS'] == 'WAITING'
    assert child.icalendar_component['STATUS'] == 'NEEDS-ACTION'
    assert warnings == ["Not completing 'task odd': STATUS is WAITING"]

def test_complete_skips_event_child():
    """A task may have an event (or journal) as a child; it has no
    completion state and is left alone instead of crashing"""
    from caldav import Event
    parent = _todo_with_uid('parent')
    event = Event(data="""BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Example Corp.//CalDAV Client//EN
BEGIN:VEVENT
UID:event-child
DTSTAMP:20200516T060000Z
DTSTART:20200516T080000Z
DTEND:20200516T081000Z
SUMMARY:an event
END:VEVENT
END:VCALENDAR
""")
    def relships(obj, reltype_wanted=None, cache=None):
        return {'CHILD': [event] if obj is parent else []}
    warnings = []
    with patch('plann.lib._relships_by_type', side_effect=relships), \
         patch.object(Todo, 'save'), patch.object(Todo, 'load'):
        _complete(parent, err_callback=warnings.append)
    assert parent.icalendar_component['STATUS'] == 'COMPLETED'
    assert warnings == []


def test_list_json():
    """`list --json` dumps the selection as one jCal (RFC 7265) calendar,
    like `--ics` does as iCalendar.
    https://github.com/pycalendar/plann/issues/82"""
    import json

    from plann.lib import _list
    objs = [_todo_with_rels('a', []), _todo_with_rels('b', [])]
    with patch('plann.lib.click.echo') as echo:
        _list(objs, as_json=True)
    jcal = json.loads(echo.call_args.args[0])
    assert jcal[0] == 'vcalendar'
    uids = [prop[3] for comp in jcal[2] for prop in comp[1] if prop[0] == 'uid']
    assert uids == ['a', 'b']


def test_list_json_empty():
    """An empty selection still gives valid json."""
    import json

    from plann.lib import _list
    with patch('plann.lib.click.echo') as echo:
        _list([], as_json=True)
    jcal = json.loads(echo.call_args.args[0])
    assert jcal[0] == 'vcalendar'
    assert {prop[0] for prop in jcal[1]} >= {'version', 'prodid'}
    assert jcal[2] == []


def _event_in_oslo(uid):
    from caldav import Event
    obj = Event()
    obj.data = (
        "BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//Example Corp.//CalDAV Client//EN\n"
        "BEGIN:VTIMEZONE\nTZID:Europe/Oslo\n"
        "BEGIN:STANDARD\nDTSTART:19701025T030000\nTZOFFSETFROM:+0200\nTZOFFSETTO:+0100\n"
        "RRULE:FREQ=YEARLY;BYMONTH=10;BYDAY=-1SU\nEND:STANDARD\n"
        "END:VTIMEZONE\n"
        f"BEGIN:VEVENT\nUID:{uid}\nDTSTART;TZID=Europe/Oslo:20261021T100000\n"
        f"SUMMARY:event {uid}\nEND:VEVENT\nEND:VCALENDAR"
    )
    return obj


def test_list_ics_does_not_touch_the_objects():
    """Merging the selection into one calendar must not modify the
    (cached) icalendar instance of the first object."""
    from plann.lib import _list
    objs = [_event_in_oslo('a'), _event_in_oslo('b')]
    for as_json in (False, True):
        with patch('plann.lib.click.echo'):
            _list(objs, ics=not as_json, as_json=as_json)
    assert len(objs[0].icalendar_instance.subcomponents) == 2


def test_list_json_one_vtimezone_per_tzid():
    import json

    from plann.lib import _list
    with patch('plann.lib.click.echo') as echo:
        _list([_event_in_oslo('a'), _event_in_oslo('b')], as_json=True)
    names = [comp[0] for comp in json.loads(echo.call_args.args[0])[2]]
    assert names == ['vtimezone', 'vevent', 'vevent']


def _edit_set(obj, arg, value):
    """--set-<arg>, the way the edit command applies it"""
    for k, v in _process_set_arg(arg, value, keep_category=True).items():
        _set_something(obj, k, v)


@pytest.mark.parametrize("arg", ['comment', 'contact'])
def test_set_repeatable_text_property(arg):
    """--set-comment and --set-contact are repeatable (click hands over a
    tuple); the tuple was stored as its repr, COMMENT:('hello'\\,).
    https://github.com/pycalendar/plann/issues/66"""
    t = Todo()
    t.data = todo.replace('END:VTODO', f'{arg.upper()}:old\nEND:VTODO')
    _edit_set(t, arg, ('hello',))
    assert str(t.icalendar_component[arg]) == 'hello'
    _edit_set(t, arg, ('one', 'two, with a comma'))
    assert [str(x) for x in t.icalendar_component[arg]] == ['one', 'two, with a comma']
    assert "('" not in t.data


@pytest.mark.parametrize("value", ['44.433319;-25.9955184', '44.433319,-25.9955184', '44.433319; -25.9955184'])
def test_set_geo(value):
    """The first two characters were stored as the coordinates.
    https://github.com/pycalendar/plann/issues/103"""
    t = Todo()
    t.data = todo
    _edit_set(t, 'geo', value)
    assert 'GEO:44.433319;-25.9955184' in t.data


@pytest.mark.parametrize("value", ['44.4', '44,4;25,9', 'here;there', '(44.4, 25.9)', '91;0', '0;181', 'nan;0'])
def test_set_geo_invalid(value):
    with pytest.raises(click.BadParameter, match='latitude;longitude'):
        _process_set_arg('geo', value)


@pytest.mark.parametrize("arg, value", [
    ('comment', ('',)),
    ('contact', ('',)),
    ('location', ''),
    ('geo', ''),
    ('description', ''),
    ('priority', ''),
    ('rrule', ''),
    ('categories', ('',)),
    ('resources', ('',)),
    ('due', ''),
    ('dtstart', ''),
    ('duration', ''),
])
def test_set_empty_clears_property(arg, value):
    """--set-<attr>="" removes the property instead of storing an empty
    value (or the repr of a tuple holding one).
    https://github.com/pycalendar/plann/issues/66"""
    t = Todo()
    t.data = todo.replace('END:VTODO', 'COMMENT:a\nCOMMENT:b\nCONTACT:c\nLOCATION:d\nGEO:1;2\n'
                          'RRULE:FREQ=WEEKLY\nCATEGORIES:e,f\nRESOURCES:g\nEND:VTODO')
    if arg == 'duration':
        t.data = t.data.replace('DUE:19970416T045959Z', 'DURATION:PT1H')
    assert arg in t.icalendar_component
    _edit_set(t, arg, value)
    assert arg not in t.icalendar_component
    assert 'SUMMARY:Fix a party' in t.data


def test_set_category_empty_appends_nothing():
    """The singular (appending) --set-category="" leaves CATEGORIES as it is"""
    t = Todo()
    t.data = todo.replace('END:VTODO', 'CATEGORIES:e,f\nEND:VTODO')
    _edit_set(t, 'category', ('',))
    assert _comma_list_set(t, 'CATEGORIES') == {'e', 'f'}


@pytest.mark.parametrize("comp_name, extra, arg", [
    ('VTODO', '', 'dtstamp'),
    ('VEVENT', '', 'dtstart'),
    ('VTODO', 'DURATION:PT1H\n', 'dtstart'),
])
def test_set_empty_refused_where_required(comp_name, extra, arg):
    """Clearing a property the item cannot be without is an error: DTSTAMP
    always, DTSTART on an event or on an item with a DURATION"""
    obj = (Event if comp_name == 'VEVENT' else Todo)()
    data = todo.replace('VTODO', comp_name)
    data = data.replace('DUE:19970416T045959Z\n', extra or ('DTEND:19970416T045959Z\n' if comp_name == 'VEVENT' else 'DUE:19970416T045959Z\n'))
    obj.data = data
    with pytest.raises(click.UsageError, match=arg.upper()):
        _edit_set(obj, arg, '')
    assert arg in obj.icalendar_component


@pytest.mark.parametrize("objclass, comp_name, arg", [
    (Event, 'VEVENT', 'due'),
    (Todo, 'VTODO', 'dtend'),
])
def test_set_empty_wrong_end(objclass, comp_name, arg):
    """--set-due= on an event is the same error as --set-due=<time>"""
    obj = objclass()
    obj.data = todo.replace('VTODO', comp_name).replace('DUE:', 'DTEND:' if comp_name == 'VEVENT' else 'DUE:')
    with pytest.raises(click.UsageError, match=comp_name):
        _edit_set(obj, arg, '')


def test_set_mixed_empty_and_value():
    t = Todo()
    t.data = todo
    _edit_set(t, 'comment', ('a', ''))
    assert str(t.icalendar_component['comment']) == 'a'


@pytest.mark.parametrize("value, expected", [
    (('uid-1',), ['uid-1']),
    (('uid-1', ''), ['uid-1']),
    ('uid-1', ['uid-1']),   ## interactive "set parent=uid-1"
])
def test_process_set_relation(value, expected):
    assert _process_set_arg('parent', value, keep_category=True) == {'parent': expected}


def test_set_empty_relation_is_noop():
    t = Todo()
    t.data = todo
    with patch.object(Todo, 'set_relation') as set_relation:
        _edit_set(t, 'parent', ('',))
        _edit_set(t, 'child', '')
    set_relation.assert_not_called()


def _todo_with(dtstart_line, end_line):
    t = Todo()
    t.data = ("BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:x\nBEGIN:VTODO\nUID:a\nDTSTAMP:20261101T000000Z\n"
              f"SUMMARY:x\n{dtstart_line}\n{end_line}\nEND:VTODO\nEND:VCALENDAR\n")
    return t

@pytest.mark.parametrize("dtstart_line,end_line,hours", [
    ## date-valued DTSTART on the same day as a timestamp DUE
    ("DTSTART;VALUE=DATE:20261101", "DUE:20261101T120000Z", 12),
    ("DTSTART;VALUE=DATE:20261101", "DUE:20261102T120000Z", 36),
    ## DTSTART == DUE
    ("DTSTART:20261101T120000Z", "DUE:20261101T120000Z", 0),
    ("DTSTART:20261101T100000Z", "DUE:20261101T120000Z", 2),
    ## the date next to a named timezone, or a floating timestamp
    ("DTSTART;VALUE=DATE:20261101", "DUE;TZID=Europe/Oslo:20261101T120000", 12),
    ("DTSTART;VALUE=DATE:20261101", "DUE:20261101T120000", 12),
])
def test_procrastinate_moves_dtstart(dtstart_line, end_line, hours, monkeypatch):
    ## a date next to a UTC timestamp becomes midnight in the implicit
    ## timezone: make that UTC, so the hours above hold everywhere
    from zoneinfo import ZoneInfo

    from plann import timespec
    monkeypatch.setitem(vars(timespec.tz), "_implicit_timezone", ZoneInfo("UTC"))
    _check_moves_dtstart(dtstart_line, end_line, hours, '14d')

def test_procrastinate_zero_duration_to_absolute_date():
    """a naive postpone target must not leave DTSTART floating next to a UTC DUE"""
    t = _todo_with("DTSTART:20261101T120000Z", "DUE:20261101T120000Z")
    with patch.object(t, 'save'):
        _procrastinate([t], '2027-01-05')
    comp = t.icalendar_component
    assert comp['DTSTART'].dt == comp['DUE'].dt
    assert t.get_duration() == timedelta(0)

def test_procrastinate_zero_duration_property():
    """DTSTART with DURATION:PT0S (no DUE) moves too, keeping the zero duration"""
    t = _todo_with("DTSTART:20261101T120000Z", "DURATION:PT0S")
    with patch.object(t, 'save'):
        _procrastinate([t], '14d')
    assert t.get_duration() == timedelta(0)
    assert _ensure_ts(t.icalendar_component['DTSTART'].dt) > datetime.now(timezone.utc)

def test_procrastinate_dtstart_only_left_alone():
    t = _todo_with("DTSTART:20261101T120000Z", "SUMMARY:y")
    with patch.object(t, 'save'):
        _procrastinate([t], '14d')
    assert t.icalendar_component['DTSTART'].dt == datetime(2026, 11, 1, 12, tzinfo=timezone.utc)

def _check_moves_dtstart(dtstart_line, end_line, hours, delay):
    """DTSTART moves along with DUE, keeping the duration (which is
    used as a time estimate), also when the duration is zero or the
    DTSTART is a date and the DUE a timestamp"""
    t = _todo_with(dtstart_line, end_line)
    with patch.object(t, 'save'):
        _procrastinate([t], delay)
    comp = t.icalendar_component
    assert comp['DUE'].dt - comp['DTSTART'].dt == timedelta(hours=hours)
    assert _ensure_ts(comp['DTSTART'].dt) > datetime.now(timezone.utc)

def test_procrastinate_never_leaves_dtstart_after_due(monkeypatch):
    """West of UTC, a date next to an early-morning UTC DUE becomes a local
    midnight after the DUE; the postponed task must not keep DTSTART after
    DUE, but get DTSTART at the DUE, like a zero duration"""
    from zoneinfo import ZoneInfo

    from plann import timespec
    monkeypatch.setitem(vars(timespec.tz), "_implicit_timezone", ZoneInfo("America/New_York"))
    t = _todo_with("DTSTART;VALUE=DATE:20261101", "DUE:20261101T020000Z")
    with patch.object(t, 'save'):
        _procrastinate([t], '14d')
    comp = t.icalendar_component
    assert comp['DTSTART'].dt == comp['DUE'].dt

def test_fix_mismatched_date_types_on_event_with_dtend():
    """An event has DTEND rather than DUE"""
    from caldav import Event

    from plann.lib import _fix_mismatched_date_types
    e = Event(data=("BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:x\nBEGIN:VEVENT\nUID:e\n"
                    "DTSTAMP:20261101T000000Z\nDTSTART;VALUE=DATE:20261101\n"
                    "DTEND;TZID=Europe/Oslo:20261101T120000\nEND:VEVENT\nEND:VCALENDAR\n"))
    comp = e.icalendar_component
    _fix_mismatched_date_types(comp)
    assert b'DTSTART;TZID=Europe/Oslo:20261101T000000' in comp.to_ical()
    assert 'DUE' not in comp
