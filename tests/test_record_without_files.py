#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""A document record EIS publishes with an empty file list.

README, "Partial success is failure" and the paragraph after it:

  * a record whose own page carries `ViewDocumentModel_Files_items = []` and for which EIS
    gives no archive is named in the manifest's `withheld_records`, and the rest of the
    tender is fetched
  * an empty list with an archive EIS does give: the archive is used
  * a page without that list still fails the tender
  * a tender where no record holds a file fails

No network and no sleep: EIS is a fake portal that records every request it is asked.
"""

import io
import json
import os
import shutil
import sys
import tempfile
import unittest
import zipfile
from unittest import mock
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import eis_fetch

FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures",
                       "document_rules.json")
with open(FIXTURE, encoding="utf-8") as _fh:
    RULES = json.load(_fh)

URL = "https://www.eis.gov.lv/EKEIS/Supplier/Procurement/500"

EMPTY = "<div>var ViewDocumentModel_Files_items = [];</div>"
EMPTY_SPACED = "<div>var ViewDocumentModel_Files_items = [  \n ];</div>"
NO_LIST = "<div>Dokuments</div>"
JSON_ANSWER = '{"error": "refused"}'


def zip_bytes(members):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, blob in members.items():
            z.writestr(name, blob)
    return buf.getvalue()


def record(rid, title, type_title=None):
    """A record as the PAGE gives it, for the pages of the `fetch` tests."""
    return {"Id": rid, "Title": title, "TypeTitle": type_title or title, "TypeCode": "PRCDOC",
            "PublishDate": "2026-11-01",
            "DocumentTitle": {"Title": title, "ShowDownloadIcon": True}}


def normalised_record(rid, title):
    """A record as the fetch has already normalised it, the shape `list_files` takes."""
    return {"id": rid, "title": title, "type_code": "PRCDOC",
            "document_link_type_code": "PRCDOC"}


def page(actual, archive=()):
    return ('<html><title>Iepirkums</title>'
            '<input name="__RequestVerificationToken" type="hidden" value="tok123" />'
            '<script>var ActualDocuments_items = %s;\nvar HistoricalDocuments_items = %s;'
            '</script></html>' % (json.dumps(actual), json.dumps(list(archive))))


def listing(files):
    return "<div>var ViewDocumentModel_Files_items = %s;</div>" % json.dumps(files)


class Portal(object):
    """EIS as far as the fetch can see it, with a log of every request.

    `answers` is the raw text the document page gives per record id."""

    def __init__(self, html, answers=None, zips=None, files=None):
        self.html, self.answers = html, answers or {}
        self.zips, self.files = zips or {}, files or {}
        self.requests = []

    def curl(self, workdir, referer):
        return FakeCurl(self)


class FakeCurl(object):
    def __init__(self, portal):
        self.portal = portal

    def get_text(self, url):
        self.portal.requests.append(("page",))
        return self.portal.html

    def get_file(self, url, dest):
        q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
        if "DownloadDocumentFilesInZip" in url:
            self.portal.requests.append(("zip", q["Id"]))
            blob = self.portal.zips.get(q["Id"])
        else:
            self.portal.requests.append(("file", q["Id"], q["FileId"]))
            blob = self.portal.files.get(q["FileId"])
        with open(dest, "wb") as fh:
            fh.write(blob if blob is not None else b"<html>refused</html>")
        return {"content-type": "application/octet-stream" if blob is not None
                else "text/html"}

    def post_json(self, url, payload, token):
        rid = str(payload["Id"])
        self.portal.requests.append(("list", rid))
        return self.portal.answers.get(rid, NO_LIST)


class OnePage(object):
    """A client that only answers the document page, for `list_files` alone."""

    def __init__(self, text):
        self.text, self.posted = text, []

    def post_json(self, url, payload, token):
        self.posted.append(url)
        return self.text

    def get_text(self, url):
        raise AssertionError("list_files must post, not get")

    def get_file(self, url, dest):
        raise AssertionError("list_files must not download")


# --------------------------------------------------------------------------- list_files
class ListFiles(unittest.TestCase):
    def list_files(self, text):
        curl = OnePage(text)
        try:
            return eis_fetch.list_files(curl, "500", normalised_record(32, "Grozījumi"),
                                        "tok123")
        finally:
            self.assertTrue(curl.posted)
            for url in curl.posted:
                self.assertIn("/EKEIS/Document/ViewDocument", url)

    def test_an_empty_list_raises_no_files(self):
        with self.assertRaises(eis_fetch.NoFiles):
            self.list_files(EMPTY)

    def test_an_empty_list_with_spaces_raises_no_files(self):
        with self.assertRaises(eis_fetch.NoFiles):
            self.list_files(EMPTY_SPACED)

    def test_no_files_is_a_fail(self):
        self.assertTrue(issubclass(eis_fetch.NoFiles, eis_fetch.Fail))

    def test_a_page_without_the_list_is_a_fail_but_not_no_files(self):
        with self.assertRaises(eis_fetch.Fail) as cm:
            self.list_files(NO_LIST)
        self.assertNotIsInstance(cm.exception, eis_fetch.NoFiles)

    def test_a_json_answer_is_a_fail_but_not_no_files(self):
        with self.assertRaises(eis_fetch.Fail) as cm:
            self.list_files(JSON_ANSWER)
        self.assertNotIsInstance(cm.exception, eis_fetch.NoFiles)


# --------------------------------------------------------------------------- fetch
# Three actual records, the middle one published with no file:
#   31 Nolikums                  one file, also as its record archive
#   32 Grozījumi                 an empty file list and no archive
#   33 Tehniskā specifikācija    one file, also as its record archive
def three_records(**overrides):
    actual = [record(31, "Nolikums"), record(32, "Grozījumi"),
              record(33, "Tehniskā specifikācija")]
    kw = dict(
        answers={"31": listing([{"Id": 301, "Title": "Nolikums.pdf"}]),
                 "32": EMPTY,
                 "33": listing([{"Id": 331, "Title": "Tehniskā specifikācija.pdf"}])},
        zips={"31": zip_bytes({"Nolikums.pdf": b"%PDF nolikums"}),
              "33": zip_bytes({"Tehniskā specifikācija.pdf": b"%PDF spec"})},
        files={"301": b"%PDF nolikums", "331": b"%PDF spec"})
    kw.update(overrides)
    return Portal(page(actual), **kw)


class FetchCase(unittest.TestCase):
    def setUp(self):
        self.fresh_out()
        for name in ("Curl", "PAUSE_BETWEEN_RECORDS"):
            self.addCleanup(setattr, eis_fetch, name, getattr(eis_fetch, name))
        eis_fetch.PAUSE_BETWEEN_RECORDS = 0
        self.stdout = mock.patch("sys.stdout", new_callable=io.StringIO)
        self.stdout.start()
        self.addCleanup(self.stdout.stop)

    def fresh_out(self):
        self.out = tempfile.mkdtemp(prefix="eis_nofiles_")
        self.addCleanup(shutil.rmtree, self.out, True)

    def fetch(self, portal, rules=RULES, **kw):
        eis_fetch.Curl = portal.curl
        return eis_fetch.fetch(URL, self.out, rules=rules, **kw)

    def manifest(self):
        with open(os.path.join(self.out, "manifest.json"), encoding="utf-8") as fh:
            return json.load(fh)

    def on_disk(self):
        return set(os.listdir(os.path.join(self.out, "documents", "actual")))

    def assert_middle_withheld(self):
        doc = self.manifest()
        self.assertEqual(sorted(str(r["id"]) for r in doc["documents"]), ["31", "33"])
        withheld = {str(r["id"]): r for r in doc["withheld_records"]}
        self.assertIn("32", withheld)
        self.assertEqual(withheld["32"]["title"], "Grozījumi")
        self.assertEqual(doc["records_on_page"], 3)
        self.assertEqual(self.on_disk(), {"Nolikums.pdf", "Tehniskā specifikācija.pdf"})


class EmptyRecordWithRules(FetchCase):
    def test_the_empty_record_is_withheld_and_the_rest_is_fetched(self):
        self.fetch(three_records())
        self.assert_middle_withheld()

    def test_an_empty_list_written_with_spaces_is_the_same(self):
        portal = three_records()
        portal.answers["32"] = EMPTY_SPACED
        self.fetch(portal)
        self.assert_middle_withheld()


class EmptyRecordWithoutRules(FetchCase):
    def test_the_empty_record_is_withheld_and_the_rest_is_fetched(self):
        self.fetch(three_records(), rules=None)
        self.assert_middle_withheld()


class EmptyListButAnArchive(FetchCase):
    def portal(self):
        portal = three_records()
        portal.zips["32"] = zip_bytes({"Grozījumi Nr 1.pdf": b"%PDF grozijumi"})
        return portal

    def check(self, portal):
        self.assertIn(("zip", "32"), portal.requests)
        doc = self.manifest()
        self.assertIn("32", [str(r["id"]) for r in doc["documents"]])
        self.assertNotIn("32", [str(r["id"]) for r in doc["withheld_records"]])
        self.assertIn("Grozījumi Nr 1.pdf", self.on_disk())

    def test_with_rules_the_archive_is_used(self):
        portal = self.portal()
        self.fetch(portal)
        self.check(portal)

    def test_without_rules_the_archive_is_used(self):
        portal = self.portal()
        self.fetch(portal, rules=None)
        self.check(portal)


class StillFails(FetchCase):
    def test_a_page_without_the_list_and_no_archive_fails_the_tender(self):
        for rules in (RULES, None):
            with self.subTest(rules=rules is not None):
                self.fresh_out()
                portal = three_records()
                portal.answers["32"] = NO_LIST
                with self.assertRaises(eis_fetch.Fail) as cm:
                    self.fetch(portal, rules=rules)
                self.assertNotIsInstance(cm.exception, eis_fetch.NoFiles)

    def test_a_json_answer_and_no_archive_fails_the_tender(self):
        portal = three_records()
        portal.answers["32"] = JSON_ANSWER
        with self.assertRaises(eis_fetch.Fail):
            self.fetch(portal)

    def test_a_tender_whose_every_record_is_empty_fails(self):
        for rules in (RULES, None):
            with self.subTest(rules=rules is not None):
                self.fresh_out()
                portal = three_records(answers={"31": EMPTY, "32": EMPTY, "33": EMPTY},
                                       zips={}, files={})
                with self.assertRaises(eis_fetch.Fail):
                    self.fetch(portal, rules=rules)


if __name__ == "__main__":
    unittest.main()
