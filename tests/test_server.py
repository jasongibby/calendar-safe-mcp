import asyncio
import json
import unittest
from datetime import datetime, timedelta
from threading import get_ident
from unittest.mock import AsyncMock, Mock, patch

from calendar_safe_mcp import server


class ServerTests(unittest.TestCase):
    def test_compact_serialization_does_not_read_private_details(self):
        event = Mock()
        event.occurrenceDate.return_value = None
        event.eventIdentifier.return_value = "event-id"
        event.startDate.return_value.timeIntervalSince1970.return_value = 1_767_268_800
        event.endDate.return_value.timeIntervalSince1970.return_value = 1_767_272_400
        event.title.return_value = "Planning"
        event.calendar.return_value.title.return_value = "Work"
        event.isAllDay.return_value = False
        event.location.return_value = None
        event.hasRecurrenceRules.return_value = False

        result = server._serialize_event(event)

        self.assertNotIn("notes", result)
        self.assertNotIn("url", result)
        self.assertNotIn("alarms_minutes_before", result)
        event.notes.assert_not_called()
        event.URL.assert_not_called()
        event.alarms.assert_not_called()

    def test_event_range_is_capped_before_eventkit_query(self):
        manager = object.__new__(server.CalendarManager)
        manager.store = Mock()
        start = datetime(2026, 1, 1)

        with self.assertRaisesRegex(ValueError, "366 days"):
            manager.events(start, start + timedelta(days=367), None)

        manager.store.predicateForEventsWithStartDate_endDate_calendars_.assert_not_called()

    def test_default_query_does_not_read_notes(self):
        event = Mock()
        event.title.return_value = "Planning"

        with patch.object(
            server, "_get_manager", return_value=Mock(events=Mock(return_value=[event]))
        ):
            result = json.loads(
                asyncio.run(
                    server.list_events(
                        datetime(2026, 1, 1),
                        datetime(2026, 1, 2),
                        query="missing",
                    )
                )
            )

        self.assertEqual(result["total"], 0)
        event.notes.assert_not_called()

    def test_note_search_is_explicit(self):
        event = Mock()
        event.title.return_value = "Planning"
        event.notes.return_value = "Project lighthouse"
        event.startDate.return_value.timeIntervalSince1970.return_value = 1_767_268_800
        event.endDate.return_value.timeIntervalSince1970.return_value = 1_767_272_400
        event.occurrenceDate.return_value = None
        event.eventIdentifier.return_value = "event-id"
        event.calendar.return_value.title.return_value = "Work"
        event.isAllDay.return_value = False
        event.location.return_value = None
        event.hasRecurrenceRules.return_value = False

        with patch.object(
            server, "_get_manager", return_value=Mock(events=Mock(return_value=[event]))
        ):
            result = json.loads(
                asyncio.run(
                    server.list_events(
                        datetime(2026, 1, 1),
                        datetime(2026, 1, 2),
                        query="lighthouse",
                        search_notes=True,
                    )
                )
            )

        self.assertEqual(result["total"], 1)
        event.notes.assert_called_once()

    def test_limit_is_validated_before_calendar_access(self):
        with patch.object(server, "_eventkit", new=AsyncMock()) as eventkit:
            with self.assertRaisesRegex(ValueError, "between 1 and 1000"):
                asyncio.run(server.list_events(datetime(2026, 1, 1), datetime(2026, 1, 2), limit=0))
        eventkit.assert_not_awaited()

    def test_invalid_ranges_are_rejected_before_calendar_access(self):
        start = datetime(2026, 1, 1)
        for end in (start, start + timedelta(days=367)):
            with self.subTest(end=end):
                with patch.object(server, "_get_manager") as get_manager:
                    with self.assertRaises(ValueError):
                        asyncio.run(server.list_events(start, end))
                get_manager.assert_not_called()

    def test_negative_alarms_are_rejected_before_calendar_access(self):
        with patch.object(server, "_get_manager") as get_manager:
            with self.assertRaisesRegex(ValueError, "alarm offsets"):
                asyncio.run(
                    server.create_event(
                        "Planning",
                        datetime(2026, 1, 1),
                        datetime(2026, 1, 2),
                        alarms_minutes_before=[-1],
                    )
                )
        get_manager.assert_not_called()

    def test_failed_update_does_not_mutate_event(self):
        event = Mock()
        event.hasRecurrenceRules.return_value = False
        event.startDate.return_value.timeIntervalSince1970.return_value = datetime(
            2026, 1, 2
        ).timestamp()
        event.endDate.return_value.timeIntervalSince1970.return_value = datetime(
            2026, 1, 3
        ).timestamp()
        event.setEndDate_.side_effect = lambda value: setattr(
            event.endDate.return_value.timeIntervalSince1970, "return_value", value.timestamp()
        )
        manager = Mock()
        manager.event.return_value = event
        with patch.object(server, "_get_manager", return_value=manager):
            with self.assertRaisesRegex(ValueError, "end must be after start"):
                asyncio.run(
                    server.update_event("event-id", title="Changed", end=datetime(2026, 1, 1))
                )
        event.setTitle_.assert_not_called()
        event.setEndDate_.assert_not_called()
        manager.store.saveEvent_span_error_.assert_not_called()

    def test_invalid_update_alarms_do_not_mutate_event(self):
        event = Mock()
        event.hasRecurrenceRules.return_value = False
        event.startDate.return_value.timeIntervalSince1970.return_value = 1
        event.endDate.return_value.timeIntervalSince1970.return_value = 2
        manager = Mock()
        manager.event.return_value = event
        with patch.object(server, "_get_manager", return_value=manager):
            with self.assertRaisesRegex(ValueError, "alarm offsets"):
                asyncio.run(
                    server.update_event("event-id", title="Changed", alarms_minutes_before=[-1])
                )
        event.setTitle_.assert_not_called()
        manager.store.saveEvent_span_error_.assert_not_called()

    def test_event_serialization_stays_on_eventkit_thread(self):
        caller_thread = get_ident()
        threads = []
        event = Mock()
        event.title.side_effect = lambda: threads.append(get_ident()) or "Planning"
        event.occurrenceDate.return_value = None
        event.eventIdentifier.return_value = "event-id"
        event.startDate.return_value.timeIntervalSince1970.return_value = 1
        event.endDate.return_value.timeIntervalSince1970.return_value = 2
        event.calendar.return_value.title.return_value = "Work"
        event.isAllDay.return_value = False
        event.location.return_value = None
        event.hasRecurrenceRules.return_value = False
        manager = Mock()
        manager.events.side_effect = lambda *args: threads.append(get_ident()) or [event]
        with patch.object(server, "_get_manager", return_value=manager):
            result = json.loads(
                asyncio.run(server.list_events(datetime(2026, 1, 1), datetime(2026, 1, 2)))
            )
        self.assertEqual(result["total"], 1)
        self.assertEqual(len(set(threads)), 1)
        self.assertNotEqual(threads[0], caller_thread)


LOCAL_START = datetime(2026, 1, 5, 9)


def make_event(start=LOCAL_START, end=None, *, all_day=False):
    event = Mock()
    event.eventIdentifier.return_value = "event-id"
    event.title.return_value = "Planning"
    event.location.return_value = None
    event.calendar.return_value.title.return_value = "Work"
    event.isAllDay.return_value = all_day
    event.hasRecurrenceRules.return_value = False
    end = end or start + timedelta(hours=1)
    for getter, value in (
        (event.startDate, start),
        (event.endDate, end),
        (event.occurrenceDate, start),
    ):
        getter.return_value.timeIntervalSince1970.return_value = value.timestamp()
    return event


def make_calendar(name, identifier):
    calendar = Mock()
    calendar.title.return_value = name
    calendar.calendarIdentifier.return_value = identifier
    calendar.source.return_value.title.return_value = "iCloud"
    calendar.allowsContentModifications.return_value = True
    return calendar


def make_manager(event=None, calendars=()):
    """Build a real manager over a fake store that honors the queried date window."""
    manager = object.__new__(server.CalendarManager)
    manager.store = Mock()
    manager.store.calendarsForEntityType_.return_value = list(calendars)
    manager.store.saveEvent_span_error_.return_value = (True, None)
    manager.store.predicateForEventsWithStartDate_endDate_calendars_.side_effect = (
        lambda start, end, _: (start.timestamp(), end.timestamp())
    )

    def matching(window):
        starts = event.startDate().timeIntervalSince1970()
        ends = event.endDate().timeIntervalSince1970()
        return [event] if starts < window[1] and ends > window[0] else []

    manager.store.eventsMatchingPredicate_.side_effect = matching
    return manager


class RegressionTests(unittest.TestCase):
    def run_tool(self, manager, tool, *args, **kwargs):
        with patch.object(server, "_get_manager", return_value=manager):
            return json.loads(asyncio.run(tool(*args, **kwargs)))

    def create(self, *args, **kwargs):
        event = make_event()
        with patch.object(server, "EKEvent") as event_class:
            event_class.eventWithEventStore_.return_value = event
            self.run_tool(make_manager(), server.create_event, "Planning", *args, **kwargs)
        return event

    def test_listed_ids_can_be_looked_up(self):
        event = make_event()
        self.assertIs(make_manager(event).event(server._occurrence_id(event)), event)

    def test_malformed_and_stale_ids_are_rejected(self):
        manager = make_manager(make_event())
        for event_id in ("nonsense", "event-id::nonsense", "other-id::2026-01-05T09:00:00"):
            with self.subTest(event_id=event_id), self.assertRaises(ValueError):
                manager.event(event_id)

    def test_invalid_urls_are_rejected_before_calendar_access(self):
        for url in ("http://[bad", "not a url", "example.com"):
            with self.subTest(url=url), patch.object(server, "_get_manager") as get_manager:
                with self.assertRaisesRegex(ValueError, "url"):
                    asyncio.run(server.update_event("event-id", url=url))
                with self.assertRaisesRegex(ValueError, "url"):
                    asyncio.run(
                        server.create_event(
                            "Planning", LOCAL_START, LOCAL_START + timedelta(hours=1), url=url
                        )
                    )
                get_manager.assert_not_called()

    def test_url_validation_does_not_depend_on_the_macos_version(self):
        # Some macOS versions return an NSURL for malformed input instead of None.
        for url in ("http://[bad", "not a url"):
            with self.subTest(url=url), patch.object(server, "NSURL"):
                with self.assertRaisesRegex(ValueError, "url must be a valid absolute URL"):
                    server._native_url(url)

    def test_empty_url_clears_the_existing_url(self):
        event = make_event()
        self.run_tool(
            make_manager(event), server.update_event, server._occurrence_id(event), url=""
        )
        event.setURL_.assert_called_once_with(None)

    def test_failed_save_rolls_back_the_event(self):
        event = make_event()
        manager = make_manager(event)
        manager.store.saveEvent_span_error_.return_value = (False, "nope")
        with self.assertRaisesRegex(RuntimeError, "could not update"):
            self.run_tool(
                manager, server.update_event, server._occurrence_id(event), title="Changed"
            )
        event.rollback.assert_called_once_with()

    def test_all_day_create_keeps_the_given_dates(self):
        for zone in ("", "+00:00", "+14:00", "-11:00"):
            with self.subTest(zone=zone):
                event = self.create(
                    datetime.fromisoformat(f"2026-01-05T00:00:00{zone}"),
                    datetime.fromisoformat(f"2026-01-06T00:00:00{zone}"),
                    all_day=True,
                )
                event.setStartDate_.assert_called_once_with(datetime(2026, 1, 5))
                event.setEndDate_.assert_called_once_with(datetime(2026, 1, 5, 23, 59, 59))

    def test_all_day_create_accepts_a_single_date(self):
        event = self.create(datetime(2026, 1, 5), datetime(2026, 1, 5), all_day=True)
        event.setEndDate_.assert_called_once_with(datetime(2026, 1, 5, 23, 59, 59))

    def test_all_day_update_treats_midnight_end_as_exclusive(self):
        event = make_event(datetime(2026, 1, 5), datetime(2026, 1, 5, 23, 59, 59), all_day=True)
        self.run_tool(
            make_manager(event),
            server.update_event,
            server._occurrence_id(event),
            end=datetime(2026, 1, 7),
        )
        event.setStartDate_.assert_not_called()
        event.setEndDate_.assert_called_once_with(datetime(2026, 1, 6, 23, 59, 59))

    def test_all_day_flag_is_set_before_dates(self):
        event = make_event(datetime(2026, 1, 5), datetime(2026, 1, 5, 23, 59, 59), all_day=True)
        self.run_tool(
            make_manager(event),
            server.update_event,
            server._occurrence_id(event),
            start=datetime(2026, 1, 5, 9),
            end=datetime(2026, 1, 5, 10),
            all_day=False,
        )
        setters = [call[0] for call in event.method_calls if call[0].startswith("set")]
        self.assertEqual(setters, ["setAllDay_", "setStartDate_", "setEndDate_"])

    def test_duplicate_calendar_names_can_be_resolved_by_id(self):
        first, second = make_calendar("Work", "id-1"), make_calendar("Work", "id-2")
        manager = make_manager(calendars=[first, second])
        self.assertIs(manager.calendar("id-2"), second)
        with self.assertRaisesRegex(ValueError, "use its id"):
            manager.calendar("Work")

    def test_list_calendars_includes_the_account(self):
        manager = make_manager(calendars=[make_calendar("Work", "id-1")])
        result = self.run_tool(manager, server.list_calendars)
        self.assertEqual(result["calendars"][0]["account"], "iCloud")

    def test_tools_are_annotated_and_return_results_once(self):
        tools = {tool.name: tool for tool in asyncio.run(server.mcp.list_tools())}
        for name in ("list_calendars", "list_events"):
            self.assertTrue(tools[name].annotations.readOnlyHint)
        self.assertFalse(tools["create_event"].annotations.destructiveHint)
        self.assertTrue(tools["update_event"].annotations.destructiveHint)
        for tool in tools.values():
            self.assertIsNone(tool.outputSchema)


if __name__ == "__main__":
    unittest.main()
