#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""A silent address is left early.

A runner whose address EIS never answers used to ask for every id and every tender, six
attempts each, before the shard went on to the next draw. With `--hand-on N` the batch stops
asking when EIS answered none of the first N targets: the rest go down as `not asked`, are
named as unanswered, and the shard is handed on. One target answered in any way among those
first N, and every target is asked. The id walk stops after `idwalk.SILENT_AFTER` ids without
one answer, writes its report as usual, and the ids it got no answer for stay for the next run.

No network: the fetch, the reading and the probe are faked, and so is the target list.
"""

import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import batch
import eis_fetch
import eis_page
import idspace
import idwalk


def url(pid):
    return "https://www.eis.gov.lv/EKEIS/Supplier/Procurement/%s" % pid


# Three-digit ids, none a substring of another, so a line naming one names no other.
PIDS = list(range(500, 511))          # eleven


class Portal(object):
    """EIS as the batch sees it: each tender id either answers or raises what it is told."""

    def __init__(self, raises=None, read_fails=()):
        self.raises = dict(raises or {})          # pid -> exception class
        self.read_fails = set(read_fails)
        self.fetched = []

    def fetch(self, target, pack, sections=None, register_uuid=None, **kw):
        pid = os.path.basename(pack)
        self.fetched.append(pid)
        exc = self.raises.get(pid)
        if exc is not None:
            raise exc("EIS returned nothing for %s" % pid)
        os.makedirs(pack, exist_ok=True)

    def post(self, pack, llm_max_files=None, **kw):
        if os.path.basename(pack) in self.read_fails:
            raise RuntimeError("normalize exited 2")


def silent(pids, **others):
    """Every id unanswered, except those named in `others` (pid -> exception class or None
    for a tender that is read)."""
    raises = {str(p): eis_fetch.Unanswered for p in pids}
    for pid, exc in others.items():
        if exc is None:
            raises.pop(str(pid), None)
        else:
            raises[str(pid)] = exc
    return raises


def not_asked(lines):
    return [l for l in lines if "not asked" in l.lower()]


class RunCase(unittest.TestCase):
    def setUp(self):
        self.out = tempfile.mkdtemp(prefix="eis_silent_")
        self.addCleanup(shutil.rmtree, self.out, True)
        old_fetch, old_post = batch.eis_fetch.fetch, batch.post_process
        self.addCleanup(lambda: setattr(batch.eis_fetch, "fetch", old_fetch))
        self.addCleanup(lambda: setattr(batch, "post_process", old_post))

    def install(self, portal):
        batch.eis_fetch.fetch = portal.fetch
        batch.post_process = portal.post

    def run_batch(self, portal, pids, **kw):
        self.install(portal)
        unanswered = []
        done, failed, withdrawn = batch.run([url(p) for p in pids], self.out,
                                            unanswered=unanswered, **kw)
        return done, failed, withdrawn, unanswered

    def assertEveryPidNamed(self, lines, pids):
        for p in pids:
            self.assertTrue(any(str(p) in l for l in lines),
                            "%s is named nowhere in %r" % (p, lines))

    def assertAllAsked(self, portal, pids):
        self.assertEqual(sorted(portal.fetched), sorted(str(p) for p in pids))


class NothingAnsweredStopsAfterN(RunCase):

    def test_the_first_two_of_eleven_are_asked(self):
        portal = Portal(raises=silent(PIDS))
        self.run_batch(portal, PIDS, hand_on=2)
        self.assertEqual(portal.fetched, [str(PIDS[0]), str(PIDS[1])])

    def test_all_eleven_are_failed_and_unanswered(self):
        portal = Portal(raises=silent(PIDS))
        done, failed, withdrawn, unanswered = self.run_batch(portal, PIDS, hand_on=2)
        self.assertEqual(done, [])
        self.assertEqual(withdrawn, [])
        self.assertEqual(len(failed), 11)
        self.assertEveryPidNamed(failed, PIDS)
        self.assertEqual(sorted(unanswered), sorted(url(p) for p in PIDS))

    def test_nine_say_not_asked_and_they_are_the_nine_never_asked(self):
        portal = Portal(raises=silent(PIDS))
        _d, failed, _w, _u = self.run_batch(portal, PIDS, hand_on=2)
        skipped = not_asked(failed)
        self.assertEqual(len(skipped), 9, failed)
        self.assertEveryPidNamed(skipped, PIDS[2:])
        for asked in PIDS[:2]:
            self.assertFalse(any(str(asked) in l for l in skipped),
                             "%s was asked yet is written as not asked" % asked)

    def test_failed_txt_names_all_eleven(self):
        portal = Portal(raises=silent(PIDS))
        self.run_batch(portal, PIDS, hand_on=2)
        with open(os.path.join(self.out, "failed.txt"), encoding="utf-8") as fh:
            lines = [l for l in fh.read().splitlines() if l]
        self.assertEqual(len(lines), 11)
        self.assertEveryPidNamed(lines, PIDS)

    def test_without_the_unanswered_list_it_still_stops(self):
        portal = Portal(raises=silent(PIDS))
        self.install(portal)
        done, failed, withdrawn = batch.run([url(p) for p in PIDS], self.out, hand_on=2)
        self.assertEqual(len(portal.fetched), 2)
        self.assertEqual(done, [])
        self.assertEqual(withdrawn, [])
        self.assertEqual(len(failed), 11)
        self.assertEqual(len(not_asked(failed)), 9)

    def test_hand_on_three_asks_three(self):
        portal = Portal(raises=silent(PIDS))
        _d, failed, _w, unanswered = self.run_batch(portal, PIDS, hand_on=3)
        self.assertEqual(len(portal.fetched), 3)
        self.assertEqual(len(not_asked(failed)), 8)
        self.assertEqual(len(unanswered), 11)


class ZeroAndTheDefaultAskEverything(RunCase):

    def test_hand_on_zero_asks_all(self):
        portal = Portal(raises=silent(PIDS))
        _d, failed, _w, unanswered = self.run_batch(portal, PIDS, hand_on=0)
        self.assertAllAsked(portal, PIDS)
        self.assertEqual(not_asked(failed), [])
        self.assertEqual(len(failed), 11)
        self.assertEqual(len(unanswered), 11)

    def test_the_default_asks_all(self):
        portal = Portal(raises=silent(PIDS))
        _d, failed, _w, unanswered = self.run_batch(portal, PIDS)
        self.assertAllAsked(portal, PIDS)
        self.assertEqual(not_asked(failed), [])
        self.assertEqual(len(failed), 11)
        self.assertEqual(len(unanswered), 11)


class OneAnswerAmongTheFirstNAsksEverything(RunCase):

    def check_all_asked(self, raises, read_fails=()):
        portal = Portal(raises=raises, read_fails=read_fails)
        _d, failed, _w, _u = self.run_batch(portal, PIDS, hand_on=2)
        self.assertAllAsked(portal, PIDS)
        self.assertEqual(not_asked(failed), [])
        return failed

    def test_first_unanswered_second_read(self):
        failed = self.check_all_asked(silent(PIDS, **{str(PIDS[1]): None}))
        self.assertEqual(len(failed), 10)

    def test_first_read_and_every_later_one_unanswered(self):
        failed = self.check_all_asked(silent(PIDS, **{str(PIDS[0]): None}))
        self.assertEqual(len(failed), 10)

    def test_first_failed_for_another_reason(self):
        failed = self.check_all_asked(silent(PIDS, **{str(PIDS[0]): eis_fetch.Fail}))
        self.assertEqual(len(failed), 11)

    def test_first_failed_while_reading(self):
        raises = silent(PIDS, **{str(PIDS[0]): None})
        failed = self.check_all_asked(raises, read_fails={str(PIDS[0])})
        self.assertEqual(len(failed), 11)

    def test_first_withdrawn(self):
        portal = Portal(raises=silent(PIDS, **{str(PIDS[0]): eis_fetch.Withdrawn}))
        _d, failed, withdrawn, unanswered = self.run_batch(portal, PIDS, hand_on=2)
        self.assertAllAsked(portal, PIDS)
        self.assertEqual(not_asked(failed), [])
        self.assertEqual(len(withdrawn), 1)
        self.assertEqual(len(failed), 10)
        self.assertEqual(len(unanswered), 10)


class NoMoreTargetsThanN(RunCase):

    def test_fewer_targets_than_n_are_all_asked(self):
        pids = PIDS[:3]
        portal = Portal(raises=silent(pids))
        _d, failed, _w, unanswered = self.run_batch(portal, pids, hand_on=5)
        self.assertAllAsked(portal, pids)
        self.assertEqual(not_asked(failed), [])
        self.assertEqual(len(failed), 3)
        self.assertEqual(sorted(unanswered), sorted(url(p) for p in pids))

    def test_exactly_n_targets_are_all_asked(self):
        pids = PIDS[:2]
        portal = Portal(raises=silent(pids))
        _d, failed, _w, unanswered = self.run_batch(portal, pids, hand_on=2)
        self.assertAllAsked(portal, pids)
        self.assertEqual(not_asked(failed), [])
        self.assertEqual(len(failed), 2)
        self.assertEqual(len(unanswered), 2)

    def test_one_target_with_hand_on_one_is_asked(self):
        pids = PIDS[:1]
        portal = Portal(raises=silent(pids))
        _d, failed, _w, _u = self.run_batch(portal, pids, hand_on=1)
        self.assertAllAsked(portal, pids)
        self.assertEqual(not_asked(failed), [])


class MainPassesHandOn(RunCase):

    def main(self, portal, pids, extra=()):
        self.install(portal)
        targets = [url(p) for p in pids]

        def targets_from(*a, **kw):
            return list(targets), {}, {}
        env = {k: v for k, v in os.environ.items() if not k.startswith("GRAPH_")}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(batch, "targets_from", targets_from), \
                mock.patch("sys.stdout", new_callable=io.StringIO), \
                mock.patch("sys.stderr", new_callable=io.StringIO):
            return batch.main(["--days", "1", "--out", self.out] + list(extra))

    def failed_txt(self):
        with open(os.path.join(self.out, "failed.txt"), encoding="utf-8") as fh:
            return [l for l in fh.read().splitlines() if l]

    def test_hand_on_two_asks_two_and_exits_refused(self):
        portal = Portal(raises=silent(PIDS))
        code = self.main(portal, PIDS, ["--hand-on", "2"])
        self.assertEqual(code, batch.EXIT_REFUSED)
        self.assertEqual(len(portal.fetched), 2)

    def test_hand_on_two_failed_txt_names_every_target(self):
        portal = Portal(raises=silent(PIDS))
        self.main(portal, PIDS, ["--hand-on", "2"])
        lines = self.failed_txt()
        self.assertEqual(len(lines), 11)
        self.assertEveryPidNamed(lines, PIDS)
        self.assertEqual(len(not_asked(lines)), 9)

    def test_without_the_flag_all_are_asked_and_the_exit_is_the_same(self):
        portal = Portal(raises=silent(PIDS))
        code = self.main(portal, PIDS)
        self.assertEqual(code, batch.EXIT_REFUSED)
        self.assertAllAsked(portal, PIDS)
        lines = self.failed_txt()
        self.assertEqual(len(lines), 11)
        self.assertEveryPidNamed(lines, PIDS)
        self.assertEqual(not_asked(lines), [])

    def test_hand_on_with_one_answer_asks_all_and_exits_zero(self):
        portal = Portal(raises=silent(PIDS, **{str(PIDS[0]): None}))
        code = self.main(portal, PIDS, ["--hand-on", "2"])
        self.assertEqual(code, 0)
        self.assertAllAsked(portal, PIDS)


class TheWalkLeavesASilentAddress(unittest.TestCase):

    # Large enough that even half of the plan, one shard of two, is longer than ten ids.
    BUDGET = "40"
    WIDTH = "80"

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="idwalk_silent_")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.state = os.path.join(self.dir, "idspace.json")
        self.out = os.path.join(self.dir, "targets.txt")
        self.report = os.path.join(self.dir, "idprobe.json")
        original = idwalk.probe
        self.addCleanup(setattr, idwalk, "probe", original)

    def write_state(self):
        with open(self.state, "w", encoding="utf-8") as fh:
            json.dump({"schema": idspace.SCHEMA, "frontier": 500, "live": [500],
                       "blank": {}, "pending": []}, fh)
        for path in (self.out, self.report):
            if os.path.exists(path):
                os.remove(path)

    def walk(self, answer, extra=()):
        """`answer(n, pid)` gives the pair for the n-th id asked (from 0)."""
        self.write_state()
        calls = []

        def probe(pid, pause):
            n = len(calls)
            calls.append(pid)
            return answer(n, pid)

        idwalk.probe = probe
        args = ["--state", self.state, "--budget", self.BUDGET, "--width", self.WIDTH,
                "--pause", "0", "--out", self.out, "--report", self.report] + list(extra)
        try:
            code = idwalk.main(args)
        except SystemExit as e:
            code = e.code
        with open(self.report, encoding="utf-8") as fh:
            written = json.load(fh)
        targets = ""
        if os.path.exists(self.out):
            with open(self.out, encoding="utf-8") as fh:
                targets = fh.read()
        return calls, written, targets, code

    @staticmethod
    def nobody(n, pid):
        return (idwalk.UNREACHABLE, "connection timed out")

    @staticmethod
    def all_blank(n, pid):
        return (idwalk.BLANK, None)

    def planned(self, extra=()):
        """A normal night: every id answered. Gives what it asked and its exit code."""
        calls, _r, _t, code = self.walk(self.all_blank, extra)
        self.assertGreater(len(calls), idwalk.SILENT_AFTER,
                           "the plan must be longer than the silent limit for this to test it")
        return calls, code

    def test_the_limit_is_ten(self):
        self.assertEqual(idwalk.SILENT_AFTER, 10)

    def test_ten_unanswered_ids_stop_the_walk(self):
        self.planned()
        calls, _r, _t, _c = self.walk(self.nobody)
        self.assertEqual(len(calls), 10)

    def test_the_report_is_written_with_no_probes(self):
        calls, report, targets, _c = self.walk(self.nobody)
        self.assertEqual(report["probes"], {})
        for pid in calls:
            self.assertNotIn(eis_page.PAGE % pid, targets)

    def test_the_exit_code_is_that_of_a_normal_run(self):
        _calls, normal = self.planned()
        _calls, _r, _t, code = self.walk(self.nobody)
        self.assertEqual(code, normal)

    def test_a_sharded_walk_stops_after_ten_too(self):
        shard = ["--shard", "1", "--of", "2"]
        self.planned(shard)
        calls, report, _t, _c = self.walk(self.nobody, shard)
        self.assertEqual(len(calls), 10)
        self.assertEqual(report["probes"], {})

    def test_one_answer_among_the_first_ten_lets_it_go_through_all(self):
        everything, _c = self.planned()
        for k in (0, 4, 9):
            calls, report, _t, _c = self.walk(
                lambda n, pid, k=k: (idwalk.BLANK, None) if n == k else self.nobody(n, pid))
            self.assertEqual(len(calls), len(everything), "answer at position %d" % k)
            self.assertEqual(list(report["probes"]), [str(calls[k])],
                             "only the answered id is recorded; the rest stay for next run")
            self.assertIs(report["probes"][str(calls[k])], False)

    def test_later_unanswered_ids_after_an_answer_do_not_stop_it(self):
        everything, _c = self.planned()
        calls, report, _t, _c = self.walk(
            lambda n, pid: (idwalk.BLANK, None) if n == 0 else self.nobody(n, pid))
        self.assertEqual(len(calls), len(everything))
        self.assertGreater(len(calls) - 1, idwalk.SILENT_AFTER)
        self.assertEqual(list(report["probes"]), [str(calls[0])])

    def test_a_published_id_among_them_is_still_handed_over(self):
        everything, _c = self.planned()
        calls, report, targets, _c = self.walk(
            lambda n, pid: (idwalk.PUBLISHED, None) if n == 3 else self.nobody(n, pid))
        self.assertEqual(len(calls), len(everything))
        found = calls[3]
        self.assertIs(report["probes"][str(found)], True)
        self.assertIn(eis_page.PAGE % found, targets)
        for pid in calls:
            if pid != found:
                self.assertNotIn(str(pid), report["probes"])


if __name__ == "__main__":
    unittest.main()
