"""Building the lead list from companies' own websites (42works asked us to), with the CASL record."""
import json
from pathlib import Path

from test_agents import Base

from outreach.agents.lead_collection import LeadCollectionAgent, name_from_address, normalise_domain, read_rows
from outreach.web import FakeFetcher

CONTACT = ("<html><title>Acme Logistics | Home</title><body><p>Contact jane.doe@acme.example.test or "
           "info@acme.example.test. Partners: someone@other.example.test</p></body></html>")


class SiteTests(Base):
    def site_collector(self, pages):
        return LeadCollectionAgent(self.ctx, FakeFetcher(pages), domain_check=lambda d: True)

    def test_published_addresses_are_added_with_name_and_evidence(self):
        added = self.site_collector({"https://acme.example.test/contact": CONTACT}).collect_website(
            "https://www.acme.example.test/", timezone="America/Toronto")
        self.assertEqual(added, 2)
        jane = self.ctx.db.one("SELECT * FROM leads WHERE email='jane.doe@acme.example.test'")
        self.assertEqual((jane["first_name"], jane["last_name"], jane["company"]), ("Jane", "Doe", "Acme Logistics"))
        self.assertEqual(jane["timezone"], "America/Toronto")
        evidence = json.loads(jane["source_evidence"])
        self.assertEqual(evidence["url"], "https://acme.example.test/contact")
        self.assertEqual(len(evidence["page_sha256"]), 64)
        self.assertTrue(evidence["fetched_at"])
        info = self.ctx.db.one("SELECT * FROM leads WHERE email='info@acme.example.test'")
        self.assertEqual(info["first_name"], "")
        self.assertIsNone(self.ctx.db.one("SELECT 1 FROM leads WHERE email='someone@other.example.test'"))

    def test_site_refusing_unsolicited_messages_is_skipped(self):
        for notice in ("Please, no unsolicited emails.", "We do not accept unsolicited commercial e-mails.",
                       "No soliciting.", "Aucune sollicitation commerciale, merci."):
            self.ctx.db.execute("DELETE FROM leads")
            page = CONTACT.replace("</p>", f" {notice}</p>")
            pages = {"https://acme.example.test/contact": CONTACT, "https://acme.example.test/about": page}
            self.assertEqual(self.site_collector(pages).collect_website("acme.example.test"), 0, notice)
            self.assertIsNone(self.ctx.db.one("SELECT 1 FROM leads"), notice)
        row = self.ctx.db.one("SELECT details FROM audit_log WHERE action='site_skipped' ORDER BY id DESC")
        self.assertIn("no-solicitation", row["details"])

    def test_csv_of_sites_runs_each_company_once(self):
        path = Path(self.tmp.name) / "sites.csv"
        path.write_text("website,company,segment,timezone\n"
                        "https://acme.example.test,Acme,logistics,America/Toronto\n"
                        "www.acme.example.test,Acme again,logistics,\n"
                        "beta.example.test,,,\n", encoding="utf-8")
        pages = {"https://acme.example.test/contact": CONTACT,
                 "https://beta.example.test": "<html><body>Write to us</body></html>"}
        summary = self.site_collector(pages).collect_sites(path)
        self.assertEqual(summary, {"sites": 2, "added": 2, "skipped": 1, "unreadable": 0})
        self.assertEqual(self.ctx.db.scalar("SELECT segment FROM leads LIMIT 1"), "logistics")

    def test_excel_csv_with_semicolons_and_capital_headers_counts_sites(self):
        # Found by Abdou in QA test 9: a file saved by Excel showed "sites": 0.
        path = Path(self.tmp.name) / "sites.csv"
        path.write_text("\ufeffWebsite; Company ;Segment;Timezone\n"
                        "https://acme.example.test;Acme;logistics;America/Toronto\n"
                        ";No site;;\n"
                        ";;;\n", encoding="utf-8")
        pages = {"https://acme.example.test/contact": CONTACT}
        summary = self.site_collector(pages).collect_sites(path)
        self.assertEqual(summary, {"sites": 1, "added": 2, "skipped": 0, "unreadable": 1})
        self.assertEqual(self.ctx.db.scalar("SELECT company FROM leads LIMIT 1"), "Acme")

    def test_helpers(self):
        self.assertEqual(normalise_domain("HTTPS://www.Acme.ca:443/contact"), "acme.ca")
        self.assertEqual(name_from_address("marie-claire@x.ca"), ("Marie", "Claire"))
        self.assertEqual(name_from_address("sales@x.ca"), ("", ""))
        self.assertEqual(name_from_address("info.desk@x.ca"), ("", ""))
        self.assertEqual(name_from_address("jd42@x.ca"), ("", ""))


class SiteCleanupTests(Base):
    def test_encoded_mailto_and_off_role_mailboxes(self):
        html = ('<html><body><a href="mailto:%20info@acme.example.test">Email</a> '
                'recruiting@acme.example.test newsletter@acme.example.test claims@acme.example.test '
                'customersupport@acme.example.test sales@acme.example.test ceo@acme.example.test</body></html>')
        collector = LeadCollectionAgent(self.ctx, FakeFetcher({"https://acme.example.test/contact": html}),
                                        domain_check=lambda d: True)
        self.assertEqual(collector.collect_website("acme.example.test"), 2)
        emails = {r["email"] for r in self.ctx.db.all("SELECT email FROM leads")}
        self.assertEqual(emails, {"info@acme.example.test", "ceo@acme.example.test"})

    def collect(self, html):
        self.ctx.db.execute("DELETE FROM leads")
        LeadCollectionAgent(self.ctx, FakeFetcher({"https://acme.example.test": html}),
                            domain_check=lambda d: True).collect_website("acme.example.test")
        return [r["email"] for r in self.ctx.db.all("SELECT email FROM leads")]

    def test_refusal_in_the_footer_or_in_other_words_skips_the_site(self):
        link = '<a href="mailto:info@acme.example.test">Email</a>'
        self.assertEqual(self.collect(f"<body><footer>{link}</footer></body>"), ["info@acme.example.test"])
        self.assertEqual(self.collect(f"<body><footer>No <b>unsolicited</b> emails, please. {link}</footer></body>"), [])
        for notice in ("Unsolicited emails will not be accepted.", "Please don't send unsolicited emails.",
                       "We are not accepting unsolicited sales emails.", "Unsolicited commercial emails are prohibited.",
                       "Pas de courriels non sollicités."):
            self.assertEqual(self.collect(f"<body><p>{notice}</p>{link}</body>"), [], notice)

    def test_json_escaped_page_data_does_not_corrupt_the_address(self):
        self.assertEqual(self.collect('<script>{"x":"\\u003einfo@acme.example.test\\u003c"}</script>'),
                         ["info@acme.example.test"])

    def test_excel_ansi_csv_and_links_with_a_query(self):
        path = Path(self.tmp.name) / "ansi.csv"
        path.write_bytes("website;company\nhttps://acme.example.test?a=1;Café Montréal\n".encode("cp1252"))
        self.assertEqual(list(read_rows(path)), [{"website": "https://acme.example.test?a=1", "company": "Café Montréal"}])
        self.assertEqual(normalise_domain("https://acme.example.test?a=1"), "acme.example.test")


class BestPracticeTargets(Base):
    def test_example_targets_have_sources_and_the_subjects_meet_them(self):
        import json
        from test_agents import ROOT
        settings = json.loads((ROOT / "config" / "campaign.example.json").read_text(encoding="utf-8"))
        practices = settings["best_practices"]
        sourced = {s["target"] for s in practices["sources"] if s["url"].startswith("https://") and s["finding"]}
        self.assertEqual(sourced, {"max_body_words", "max_subject_chars"})
        self.assertLessEqual(practices["max_body_words"], settings["max_words"])
        for subject in settings["subject_variants"].values():
            self.assertLessEqual(len(subject), practices["max_subject_chars"], subject)
