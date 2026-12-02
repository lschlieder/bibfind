import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from bibfind import bibtex, cli, sources


def record(**overrides):
    base = dict(
        type="inproceedings",
        title="Optuna: A Next-generation Hyperparameter Optimization Framework",
        authors=[("Akiba", "Takuya"), ("Sano", "Shotaro")],
        year=2019,
        container="Proceedings of the 25th ACM SIGKDD International Conference on Knowledge Discovery & Data Mining",
        pages="2623-2631",
        publisher="ACM",
        doi="10.1145/3292500.3330701",
    )
    base.update(overrides)
    return sources.Record(**base)


class RenderTests(unittest.TestCase):
    def test_key(self):
        self.assertEqual(bibtex.make_key(record()), "Akiba2019Optuna")

    def test_pages_become_en_dash(self):
        self.assertIn("pages     = {2623--2631}", bibtex.render(record()))

    def test_pages_are_idempotent(self):
        self.assertEqual(sources.normalize_pages("2623--2631"), "2623--2631")

    def test_title_keeps_capitalisation(self):
        self.assertIn("title     = {{Optuna:", bibtex.render(record()))

    def test_special_characters_escaped(self):
        self.assertIn(r"\&", bibtex.render(record()))

    def test_missing_field_is_omitted_not_invented(self):
        output = bibtex.render(record(pages=None))
        self.assertNotIn("pages", output)
        self.assertIn("booktitle", output)

    def test_preprint_uses_eprint_fields(self):
        output = bibtex.render(record(
            type="misc", container=None, pages=None, publisher="arXiv",
            eprint="1706.03762", eprint_archive="arXiv", eprint_class="cs.CL",
        ))
        self.assertIn("@misc{", output)
        self.assertIn("archivePrefix = {arXiv}", output)
        self.assertIn("primaryClass  = {cs.CL}", output)
        self.assertNotIn("publisher", output)

    def test_legacy_transliterates(self):
        output = bibtex.render(record(authors=[("Döbeli Honegger", "Beat")]), mode="legacy")
        self.assertIn("Dobeli Honegger, Beat", output)

    def test_provenance_is_a_comment(self):
        output = bibtex.render(record(), notes=["bibfind test"])
        self.assertIn("% bibfind test", output)

    def test_organisation_author_kept_braced(self):
        output = bibtex.render(record(authors=[("{OpenAI}", "")]))
        self.assertIn("{OpenAI}", output)


class NameTests(unittest.TestCase):
    def test_comma_form(self):
        self.assertEqual(sources._split_name("Vaswani, Ashish"), ("Vaswani", "Ashish"))

    def test_pubmed_form(self):
        self.assertEqual(sources._split_name("Sykes B"), ("Sykes", "B"))

    def test_natural_order(self):
        self.assertEqual(sources._split_name("Takuya Akiba"), ("Akiba", "Takuya"))

    def test_leading_comma(self):
        self.assertEqual(sources._split_name(", Gabriel"), ("Gabriel", ""))


class ScoringTests(unittest.TestCase):
    def test_pasted_title_is_exact(self):
        self.assertEqual(sources.title_exactness("Attention Is All You Need", "Attention Is All You Need"), 1.0)

    def test_extra_title_words_lower_exactness(self):
        score = sources.title_exactness("Attention Is All You Need", "Attention Is All You Need In Speech Separation")
        self.assertLess(score, 0.8)

    def test_venue_terms_count_for_recall(self):
        score = sources.title_score("optuna kdd 2019", "Optuna: A Framework", "KDD", 2019)
        self.assertEqual(score, 1.0)

    def test_no_overlap(self):
        self.assertEqual(sources.title_score("quantum toaster", "Attention Is All You Need"), 0.0)


class DecisionTests(unittest.TestCase):
    def candidate(self, doi, title, score=1.0, match=1.0, citations=0, year=2020, type_="article"):
        return {"doi": doi, "title": title, "score": score, "match": match,
                "citations": citations, "year": year, "type": type_}

    def test_exact_title_resolves(self):
        chosen, status = cli._pick([self.candidate("10.1/a", "Attention Is All You Need")])
        self.assertEqual(status, "ok")
        self.assertEqual(chosen["doi"], "10.1/a")

    def test_partial_match_is_ambiguous(self):
        chosen, status = cli._pick([self.candidate("10.1/a", "Attention Is All You Need", match=0.6)])
        self.assertIsNone(chosen)
        self.assertEqual(status, "ambiguous")

    def test_no_match_is_not_found(self):
        chosen, status = cli._pick([self.candidate("10.1/a", "Something Else", score=0.2, match=0.1)])
        self.assertIsNone(chosen)
        self.assertEqual(status, "not_found")

    def test_empty_is_not_found(self):
        self.assertEqual(cli._pick([]), (None, "not_found"))

    def test_same_title_prefers_the_cited_work(self):
        candidates = [
            self.candidate("10.1/impostor", "Attention Is All You Need", citations=0, year=2026),
            self.candidate("10.1/real", "Attention Is All You Need", citations=100000, year=2017),
        ]
        chosen, status = cli._pick(candidates)
        self.assertEqual(status, "ok")
        self.assertEqual(chosen["doi"], "10.1/real")


if __name__ == "__main__":
    unittest.main()
