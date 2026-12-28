#!/usr/bin/env python3
"""Unit tests for ai-citation-verifier."""
import unittest

import verify_citations as vc


class TestCitationVerifier(unittest.TestCase):
    def test_root_domain_collapses_subdomains_and_preserves_cctlds(self) -> None:
        self.assertEqual(vc.root_domain("ru.wadline.com"), "wadline.com")
        self.assertEqual(vc.root_domain("www.blog.ratingbynet.by"), "ratingbynet.by")
        self.assertEqual(vc.root_domain("news.bbc.co.uk"), "bbc.co.uk")
        self.assertEqual(vc.root_domain("sub.example.com.by"), "example.com.by")

    def test_naive_inflation_vs_verified_page_text_and_own_mirrors(self) -> None:
        entities = [
            {"name": "Alpha", "patterns": [r"\balpha\b"], "domains": ["alpha.by", "alpha.group"]},
            {"name": "Beta", "patterns": [r"\bbeta\b"], "domains": ["beta.by"]},
        ]
        answers = [
            {
                "engine": "chatgpt",
                "query": "best agencies",
                "text": "1. Alpha — strong agency.\n2. Beta — also good (https://blocked.example/beta).",
                "sources": [
                    {"url": "https://alpha.group/cases", "title": "Alpha cases"},
                    {"url": "https://beta.by/services", "title": "Beta services"},
                    {"url": "https://ru.catalog.example/top", "title": "Top agencies"},
                    {"url": "https://catalog.example/top-2026", "title": "Top agencies 2026"},
                    {"url": "https://blocked.example/beta", "title": "Profile"},
                ],
            }
        ]
        cache = {
            "https://beta.by/services": {"status": 200, "blocked": False, "text": "beta web studio services " * 40},
            "https://ru.catalog.example/top": {"status": 200, "blocked": False, "text": "rating includes alpha and beta " * 40},
            "https://catalog.example/top-2026": {"status": 200, "blocked": False, "text": "rating includes alpha only " * 40},
            "https://blocked.example/beta": {"status": 403, "blocked": True, "text": ""},
        }
        res = vc.analyze_dataset(answers, entities, cache)
        by_name = {r["name"]: r for r in res["entities"]}

        # Alpha: own mirror alpha.group excluded; beta.by excluded by page check; ru.catalog & catalog collapsed into 1 root domain!
        self.assertEqual(by_name["Alpha"]["naive_domains"], 4)
        self.assertEqual(by_name["Alpha"]["verified_domains"], 1)
        self.assertEqual(by_name["Alpha"]["verified_domain_list"], ["catalog.example"])

        # Beta: catalog.example verified by page text + blocked.example verified by same-line fallback
        self.assertEqual(by_name["Beta"]["verified_domains"], 2)
        self.assertEqual(by_name["Beta"]["verified_domain_list"], ["blocked.example", "catalog.example"])

    def test_syndication_cluster_detection(self) -> None:
        shared = {"A1", "A2", "A3", "A4", "A5"}
        d2e = {
            "rating-origin.by": shared | {"A6"},
            "portal-reprint-1.by": shared,
            "portal-reprint-2.by": shared,
            "giant-directory.by": shared | {f"D{i}" for i in range(20)},
            "unrelated-blog.by": {"B1", "B2", "B3", "B4"},
        }
        clusters = vc.detect_syndication_clusters(d2e)
        self.assertEqual(len(clusters), 1)
        self.assertEqual(clusters[0]["domain_count"], 3)
        self.assertNotIn("giant-directory.by", clusters[0]["domains"])
        self.assertEqual(clusters[0]["shared_entities_count"], 5)


if __name__ == "__main__":
    unittest.main()
