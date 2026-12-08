#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""A shard EIS answered not at all exits 3, so the workflow hands it to the next draw.

An address can go silent after the probe passed: EIS then answers none of the shard's
tenders, six attempts each. `eis_fetch.Unanswered` is the `Fail` a caller can tell apart from
a page that came back wrong, and when nothing was read and every failure was that, `batch.py`
exits 3 (`EXIT_REFUSED`). A shard that read even one tender, or failed one any other way,
exits as before.

No network: the fetch and the reading are faked, and so is the target list.
"""

import io
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import batch
import eis_fetch


def url(pid):
    return "https://www.eis.gov.lv/EKEIS/Supplier/Procurement/%s" % pid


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


class TheException(unittest.TestCase):
    def test_unanswered_is_a_fail(self):
        self.assertTrue(issubclass(eis_fetch.Unanswered, eis_fetch.Fail))

    def test_unanswered_is_caught_as_a_fail(self):
        with self.assertRaises(eis_fetch.Fail):
            raise eis_fetch.Unanswered("no page in six attempts")

    def test_the_exit_code_is_three(self):
        self.assertEqual(batch.EXIT_REFUSED, 3)


class RunCase(unittest.TestCase):
    def setUp(self):
        self.out = tempfile.mkdtemp(prefix="eis_refused_")
        self.addCleanup(shutil.rmtree, self.out, True)
        old_fetch, old_post = batch.eis_fetch.fetch, batch.post_process
        self.addCleanup(lambda: setattr(batch.eis_fetch, "fetch", old_fetch))
        self.addCleanup(lambda: setattr(batch, "post_process", old_post))

    def install(self, portal):
        batch.eis_fetch.fetch = portal.fetch
        batch.post_process = portal.post


class RunReportsUnanswered(RunCase):
    def test_an_unanswered_target_is_named_and_still_failed(self):
        self.install(Portal(raises={"101": eis_fetch.Unanswered}))
        targets = [url(100), url(101), url(102)]
        unanswered = []
        done, failed, withdrawn = batch.run(targets, self.out, unanswered=unanswered)
        self.assertEqual(unanswered, [url(101)])
        self.assertEqual(len(done), 2)
        self.assertEqual(len(failed), 1)
        self.assertIn("101", failed[0])
        self.assertEqual(withdrawn, [])

    def test_every_unanswered_target_is_appended(self):
        self.install(Portal(raises={"100": eis_fetch.Unanswered,
                                    "101": eis_fetch.Unanswered}))
        unanswered = []
        done, failed, _w = batch.run([url(100), url(101)], self.out, unanswered=unanswered)
        self.assertEqual(sorted(unanswered), sorted([url(100), url(101)]))
        self.assertEqual(done, [])
        self.assertEqual(len(failed), 2)

    def test_a_plain_fail_is_failed_and_not_unanswered(self):
        self.install(Portal(raises={"100": eis_fetch.Fail,
                                    "101": eis_fetch.Unanswered}))
        unanswered = []
        _d, failed, _w = batch.run([url(100), url(101)], self.out, unanswered=unanswered)
        self.assertEqual(unanswered, [url(101)])
        self.assertEqual(len(failed), 2)
        self.assertTrue(any("100" in f for f in failed), failed)

    def test_a_withdrawn_target_is_not_unanswered(self):
        self.install(Portal(raises={"100": eis_fetch.Withdrawn}))
        unanswered = []
        _d, failed, withdrawn = batch.run([url(100)], self.out, unanswered=unanswered)
        self.assertEqual(unanswered, [])
        self.assertEqual(failed, [])
        self.assertEqual(len(withdrawn), 1)

    def test_a_failure_while_reading_is_not_unanswered(self):
        self.install(Portal(read_fails={"100"}))
        unanswered = []
        _d, failed, _w = batch.run([url(100)], self.out, unanswered=unanswered)
        self.assertEqual(unanswered, [])
        self.assertEqual(len(failed), 1)

    def test_an_unanswered_target_lands_in_failed_txt(self):
        self.install(Portal(raises={"101": eis_fetch.Unanswered}))
        batch.run([url(100), url(101)], self.out, unanswered=[])
        with open(os.path.join(self.out, "failed.txt"), encoding="utf-8") as fh:
            lines = [l for l in fh.read().splitlines() if l]
        self.assertEqual(len(lines), 1)
        self.assertIn("101", lines[0])

    def test_without_the_list_the_run_behaves_as_before(self):
        self.install(Portal(raises={"101": eis_fetch.Unanswered}))
        done, failed, withdrawn = batch.run([url(100), url(101)], self.out)
        self.assertEqual(len(done), 1)
        self.assertEqual(len(failed), 1)
        self.assertIn("101", failed[0])
        self.assertEqual(withdrawn, [])


class MainExitCode(RunCase):
    def main(self, portal, pids):
        self.install(portal)
        targets = [url(p) for p in pids]

        def targets_from(*a, **kw):
            return list(targets), {}, {}
        env = {k: v for k, v in os.environ.items() if not k.startswith("GRAPH_")}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(batch, "targets_from", targets_from), \
                mock.patch("sys.stdout", new_callable=io.StringIO), \
                mock.patch("sys.stderr", new_callable=io.StringIO):
            return batch.main(["--days", "1", "--out", self.out])

    def test_nothing_read_and_every_failure_unanswered_exits_refused(self):
        code = self.main(Portal(raises={"100": eis_fetch.Unanswered,
                                        "101": eis_fetch.Unanswered}), [100, 101])
        self.assertEqual(code, batch.EXIT_REFUSED)
        self.assertEqual(code, 3)

    def test_one_unanswered_tender_alone_exits_refused(self):
        code = self.main(Portal(raises={"100": eis_fetch.Unanswered}), [100])
        self.assertEqual(code, 3)

    def test_one_plain_fail_among_unanswered_exits_one(self):
        code = self.main(Portal(raises={"100": eis_fetch.Unanswered,
                                        "101": eis_fetch.Fail}), [100, 101])
        self.assertEqual(code, 1)

    def test_a_reading_failure_among_unanswered_exits_one(self):
        code = self.main(Portal(raises={"100": eis_fetch.Unanswered},
                                read_fails={"101"}), [100, 101])
        self.assertEqual(code, 1)

    def test_only_plain_failures_still_exit_one(self):
        code = self.main(Portal(raises={"100": eis_fetch.Fail}), [100])
        self.assertEqual(code, 1)

    def test_one_tender_read_exits_zero_despite_unanswered(self):
        code = self.main(Portal(raises={"100": eis_fetch.Unanswered,
                                        "102": eis_fetch.Unanswered}), [100, 101, 102])
        self.assertEqual(code, 0)

    def test_every_target_withdrawn_exits_zero(self):
        code = self.main(Portal(raises={"100": eis_fetch.Withdrawn,
                                        "101": eis_fetch.Withdrawn}), [100, 101])
        self.assertEqual(code, 0)

    def test_withdrawn_beside_unanswered_still_exits_refused(self):
        # Withdrawn is not a failure, so the failures that remain are all Unanswered.
        code = self.main(Portal(raises={"100": eis_fetch.Withdrawn,
                                        "101": eis_fetch.Unanswered}), [100, 101])
        self.assertEqual(code, 3)

    def test_every_tender_read_exits_zero(self):
        code = self.main(Portal(), [100, 101])
        self.assertEqual(code, 0)


if __name__ == "__main__":
    unittest.main()
