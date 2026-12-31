# User guide for plann v1.0

NB!  Commands here are not very well tested, and it was written before the 1.0-release, so the actual interface may have changed a bit.  It's needed with automated tests verifying that all the commands here work.  And it's needed with YOUR help to test out things and report bugs!

## Command structure

Commands are on this format:

```bash
plann --global-options command --command-options subcommand --subcommand-options
```

The most up-to-date documentation can always be found through `--help`, and it's outside the scope of this document to list all the options.

```bash
plann --help
plann command --help
plann command subcommand --help
```

## Main commands

* configure - create or update a section of the configuration file interactively.  This one is not used by the primary author and is probably under-tested.  Its primary intention is to make it easy for others to use the tool.
* list-calendars - verify that it's possible to connect to the server(s) and show the calendar(s) selected
* add - for adding things to the calendar(s)
* select - for selecting, viewing, editing and deleting things from the calendar(s).

## Convenience commands

Those commands are made mostly for making `plann` more convenient to use for the primary author of the tool.  They may perhaps not be useful at all for you, YMMV.  I may eventually decide to "hide" the more obscure commands from the `--help` overview.  (TODO: figure out if subcommands can be grouped in the help printed by click)

* agenda - list up some of the upcoming events plus some of the upcoming tasks
* interactive manage-tasks - go through your tasks and make suggestions
* freebusy-sync - copy busy time between calendars, see below

Note that those commands are mostly tested against Xandikos (which plann's functional tests run on) and earlier DAViCal (see the [`docs/CALENDAR_SERVER_RECOMMENDATIONS.md`](docs/CALENDAR_SERVER_RECOMMENDATIONS.md) file).


## Global options

The global options are for setting the connection parameters to the server and choosing what calendar(s) to operate at.  Connection parameters may be typed in directly:

* `--caldav-*` to set the server connection parameters
* `--calendar-*` to choose a calendar.  If nothing is specified, the first calendar found will be utilized (on some calendar servers, this will be the default calendar).  It's possible to specify those parameters multiple times.

It's recommended to rather use a config file.  Those options can be used for specifying a config file:

* `--config-file`
* `--config-section`

The default is to utilize the `default` section of the configuration file, found on the search path shared with the caldav library (`~/.config/pycal/calendar.yaml` first; see the README).  Here is an example configuration file:

```yaml
---
work-calendar:
  caldav_url: "http://acme.example.com/caldav/"
  caldav_user: drjekyll
  caldav_pass: pencilin
  calendar_url: mycalendar
work-appointments:
  inherits: work-calendar
  calendar_url: mypatients
private-calendar:
  caldav_url: "https://ecloud.global/remote.php/dav/"
  caldav_user: mrhyde
  caldav_pass: hunter2
  calendar_name: goodgames
sinuous-deeds:
  inherits: private-calendar
  calendar_name: badgames
work:
  contains: [ 'work-calendar', 'work-appointments' ]
private:
  contains: [ 'private-calendar', 'sinous-deeds' ]
```

(TODO: the example above haven't been tested)

Multiple config sections can be specified, which may be useful for selecting things from multiple calendars.

## Adding things to the calendar

Generally it should be done like this:

```
plann add ical --ical-file=some_calendar_data.ics
plann add event --event-options 'New years party' '2022-12-31T17:00+8h'
plann add todo --todo-options 'Prepare for the new years party'
plann add journal --journal-options "Resume from the new years party" 2022-12-31 "It was awesome.  Lots of delicious food and drinks.  Lots of fireworks."
```

Most often, no options should be given to the command `add` - with the exception if one wants to add things to multiple calendars in one command.

Most of the options given after the subcommand are for populating object properties like location, categories, geo, class, etc.

On the command line, categories come in a singular and a plural form, and the difference matters: the plural form takes a comma-separated list, while the singular form takes one category, and a comma in it is kept as part of the name.  `--set-categories=boat,keyboard` gives the two categories `boat` and `keyboard`; `--set-category=boat,keyboard` gives one category named `boat,keyboard`, which is hardly ever what one wants, so plann warns about it.  Several categories can also be given by repeating the singular option: `--set-category=boat --set-category=keyboard`.  A plural option given more than once is not split either, so give all the categories in one `--set-categories`.  When editing, `--set-categories` replaces all categories, while `--add-category`/`--add-categories` (and the deprecated `--set-category`) append to them.  Resources work the same way, except that the singular form exists only as `--add-resource`.  When selecting, the meaning is different again: `--category` matches a substring of a category, `--categories` an exact category.  The interactive editor and the `check` prompt always split on comma.

`--set-comment` and `--set-contact` can be repeated to give several COMMENT or CONTACT lines.  When editing, a `--set-` option given an empty value, like `--set-comment=` or `--set-due=`, removes that property.  The exceptions are the options that append, `--set-category`, `--set-parent` and `--set-child`, where an empty value does nothing, and the properties an item cannot be without: `--set-dtstamp=`, and `--set-dtstart=` on an event or on an item with a DURATION, give an error.

`--set-geo` takes the latitude and the longitude in degrees, like `--set-geo='59.91;10.75'` (a comma works too).

The timespec of `add event` is its start, so `--set-dtstart` is not allowed there.  The end is given by an interval in the timespec (`2022-12-31T17:00+8h`), by `--set-dtend` or by `--set-duration`, only one of them.  The start and the end must both be dates (an all-day event) or both timestamps, and an all-day event lasts whole days.  As in iCalendar, the end of an all-day event is the first day after it: `plann add event 'Christmas' 2022-12-24 --set-dtend=2022-12-27` lasts three days, as does `2022-12-24+3d`.

`--set-alarm` adds a reminder to a task or an event: a duration like `10m` or `1h` (a number without a unit, like `15`, is minutes, as in most calendar software) puts it that long before the DUE of a task (or its DTSTART, if it has no DUE) or before the start of an event (`+10m` is that long after, as in iCalendar), a timestamp puts it at that time:

```
plann add todo --set-due='2022-12-31 17:00' --set-alarm=2h 'Buy fireworks'
plann add event --set-alarm=30m 'New years party' '2022-12-31T17:00+8h'
```

Other alarms (several of them, other actions) can be given as raw iCalendar lines with `plann add -l BEGIN:VALARM -l ACTION:DISPLAY -l DESCRIPTION:fireworks -l TRIGGER:-PT2H -l END:VALARM todo ...` (this needs a caldav release after 3.7.0).

## Selecting things from the calendar

```
plann select --selection-parameters select-command
```

It's usually a good idea to start with the select-command `list`, for instance:

```
plann select --todo --category computer-work list
```

Some calendar server implementations require  `--todo` or `--event` to always be given when doing selects, others not.

### Listing objects

Events can either be output as ics (`list --ics`), as json (`list --json`), or through a template.

The json output is jCal, the standard JSON representation of iCalendar (RFC 7265).  It holds everything the ics output holds, and is easier for scripts (or AI agents) to work on than template output:

```
plann select --event --start=today --end=+7d list --json
```

The templating engine is built on top of the python `string.format()`.  To learn the basics of `string.format()`, w3schools has some nice interactive thing on the web, https://www.w3schools.com/python/ref_string_format.asp

All or almost all icalendar fields should be available.  In addition, the `calendar_name` and `calendar_url` (lower case!) is available (and may be useful when listing content from several calendars).

Text fields can be accessed directly i.e. like this:

```
plann select --todo list --template='{SUMMARY} {DESCRIPTION} {LOCATION}'
```

Dates can be accessed through the dt property, and can be formatted using strftime format, like this:

```
plann select --event list --template='{DTSTART.dt:%F %H:%M:%S}: {SUMMARY}'
```

If a property is missing, the default is to insert an empty string - but it's also possible to put a default value like this:

```
plann select --event list --template='{DTSTART.dt:%F %H:%M:%S}: {SUMMARY:?(no summary given)?}'
```

It's even possible to make compounded defaults, like this:

```
plann select --todo list --template='{DUE:?{DTSTART.dt:?(Best effort)?}?:%F %H:%M:%S}: {SUMMARY:?(no summary given)?}'
```

One thing that may be particularly useful is to take out the UID fields.  With UID one can be sure to delete exactly the right row:

```
plann select --todo list --template='{UID} {SUMMARY}'
```

### Printing a UID

The subcommand `print-uid` will print out an UID.  It's for convenience, the same can be achieved by doing a `select (...) --limit 1 list --template='{UID}'`

### Editing and deleting objects

```
plann select --todo --uid=1234-5678-9abc delete
plann select --todo --category computer-work --start=2022-04-04 --end=2022-05-05 edit --complete
plann select --todo --category computer-work --overdue edit --postpone=5d
```

A child task has to be done before its parent can be completed, so completing a parent also completes its pending children and grandchildren, with a warning for each.  A recurring child moves on to its next recurrence, the same as a recurring task completed on its own.  Children are found through the parent's own `RELATED-TO;RELTYPE=CHILD` lines; a child that is linked only from its own side (`RELTYPE=PARENT`, as some other clients write it) is not found.  When a recurring parent moves on to its next recurrence, its non-recurring children stay completed and linked to it, and no fresh ones are made for the next recurrence (regenerating them is planned, see [TASK_MANAGEMENT.md](TASK_MANAGEMENT.md)).

## Sharing busy time between calendars

`freebusy-sync` copies every busy period in the selected calendars (`--config-section`, plus any given with `--caldav-url`/`--calendar-url`) into the calendar of the config section given with `--to-section`, which must resolve to exactly one calendar (set `calendar_url` or `calendar_name` in it).  The copies hold only the time, in UTC, and a fixed summary - no description, location, attendees, timezone or UID from the original.  Run it regularly, e.g. from a systemd timer: copies are moved or deleted when the original changes, and other events in the target calendar are left alone.  Copies are never copied onward, so syncing both ways is safe:

```
plann --config-section work freebusy-sync --to-section private --summary 'event from work calendar'
plann --config-section private freebusy-sync --to-section work --summary 'event from the personal calendar' --hours 9-16 --weekdays-only
```

`--hours` and `--weekdays-only` limit what is copied to working hours; an all-day event then becomes an event covering those hours.  `--dry-run` shows what would change.  If any calendar fails to load, the run stops without changing anything.  The copies carry an `X-PYCAL-FREEBUSY-SOURCE` property naming the sync (`--tag`, defaulting to the `--config-section` value); don't change the tag of a running sync, or the old copies are orphaned.

Switching from `select --freebusyhack`: delete the copies it made first.  They carry neither the tag nor a recognisable UID, so `freebusy-sync` treats them as real events and copies them back the other way.

## See also

[NEXT_LEVEL.md](NEXT_LEVEL.md) describes some of my visions on what a good calendaring system should be capable of, and does an attempt on mapping this down to the icalendar standard.
