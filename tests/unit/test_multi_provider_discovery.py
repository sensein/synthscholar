"""Unit tests for the multi-provider OA discovery feature.

Covers:
* New ``SearchStrategy`` per-provider query lists default to ``[]``.
* ``ReviewProtocol.databases`` defaults to the 10-provider fan-out set.
* ``_apply_per_db_tally`` correctly buckets each canonical OA-provider source
  name (``europe_pmc``, ``openalex``, ``crossref``, ``doaj``,
  ``semantic_scholar``, ``arxiv``, ``core``) into ``db_other_sources``.
* ``Publication.to_article`` coerces ``Optional`` fields (DOI / abstract /
  year / venue) to empty strings so OA stubs without a DOI don't crash
  ``Article``'s strict-string schema.
"""

from __future__ import annotations

from synthscholar.clients import Publication
from synthscholar.models import (
    Article,
    PRISMAFlowCounts,
    ReviewProtocol,
    SearchStrategy,
)
from synthscholar.pipeline import _apply_per_db_tally


# ─── SearchStrategy defaults ─────────────────────────────────────────────────

class TestSearchStrategyDefaults:
    def test_all_provider_query_lists_default_empty(self):
        s = SearchStrategy()
        for attr in (
            "pubmed_queries", "biorxiv_queries", "europe_pmc_queries",
            "openalex_queries", "crossref_queries", "doaj_queries",
            "semantic_scholar_queries", "arxiv_queries", "core_queries",
        ):
            assert getattr(s, attr) == [], f"{attr} should default to []"

    def test_per_provider_lists_independent(self):
        s = SearchStrategy(
            pubmed_queries=["q1[MeSH]"],
            arxiv_queries=["cat:cs.AI ti:transformer"],
            core_queries=[],
        )
        assert s.pubmed_queries == ["q1[MeSH]"]
        assert s.arxiv_queries == ["cat:cs.AI ti:transformer"]
        assert s.core_queries == []
        assert s.biorxiv_queries == []           # untouched
        assert s.semantic_scholar_queries == []  # untouched


# ─── ReviewProtocol.databases default ────────────────────────────────────────

class TestProtocolDatabasesDefault:
    def test_default_includes_all_searchable_providers(self):
        p = ReviewProtocol()
        # Searchable providers should ALL be in the default set so discovery
        # genuinely fans out unless the caller restricts.
        for db in [
            "PubMed", "bioRxiv", "medRxiv",
            "europe_pmc", "openalex", "crossref", "doaj",
            "semantic_scholar", "arxiv", "core",
        ]:
            assert db in p.databases, f"{db} missing from default ReviewProtocol.databases"

    def test_default_excludes_unpaywall(self):
        # Unpaywall is a DOI-only resolver — not a search source.
        assert "unpaywall" not in ReviewProtocol().databases

    def test_caller_can_restrict_to_subset(self):
        p = ReviewProtocol(databases=["PubMed", "europe_pmc"])
        assert p.databases == ["PubMed", "europe_pmc"]


# ─── _apply_per_db_tally with OA-provider sources ────────────────────────────

def _art(pmid: str, source: str) -> Article:
    return Article(pmid=pmid, source=source)


class TestPerDbTallyHandlesOaProviders:
    def test_each_oa_provider_lands_in_db_other_sources(self):
        arts = {
            f"{src}_{i}": _art(f"{src}_{i}", src)
            for i, src in enumerate([
                "europe_pmc", "openalex", "crossref", "doaj",
                "semantic_scholar", "arxiv", "core",
            ])
        }
        flow = PRISMAFlowCounts()
        _apply_per_db_tally(flow, arts)
        assert flow.db_other_sources == {
            "europe_pmc": 1, "openalex": 1, "crossref": 1, "doaj": 1,
            "semantic_scholar": 1, "arxiv": 1, "core": 1,
        }
        # Named buckets stay zero — these aren't pubmed/biorxiv/medrxiv/related/hop.
        assert flow.db_pubmed == 0
        assert flow.db_biorxiv == 0
        assert flow.db_medrxiv == 0

    def test_mixed_named_and_oa_sources_split_cleanly(self):
        arts = {
            "p1": _art("p1", "pubmed_search"),
            "p2": _art("p2", "pubmed_search"),
            "b1": _art("b1", "biorxiv"),
            "m1": _art("m1", "medrxiv"),
            "e1": _art("e1", "europe_pmc"),
            "e2": _art("e2", "europe_pmc"),
            "s1": _art("s1", "semantic_scholar"),
            "r1": _art("r1", "related_1"),
            "h1": _art("h1", "hop_1"),
        }
        flow = PRISMAFlowCounts()
        _apply_per_db_tally(flow, arts)
        assert flow.db_pubmed == 2
        assert flow.db_biorxiv == 1
        assert flow.db_medrxiv == 1
        assert flow.db_related == 1
        assert flow.db_hops == 1
        assert flow.db_other_sources == {"europe_pmc": 2, "semantic_scholar": 1}
        # Total reconciles.
        bucketed = (
            flow.db_pubmed + flow.db_biorxiv + flow.db_medrxiv
            + flow.db_related + flow.db_hops
            + sum(flow.db_other_sources.values())
        )
        assert bucketed == len(arts)


# ─── Publication.to_article — Optional-field coercion ────────────────────────

class TestPublicationToArticleNoneCoercion:
    """Regression: OA providers (CrossRef / DOAJ / CORE / arXiv) frequently
    return Publication records with ``doi=None`` or ``abstract=None``.
    ``Article``'s schema is strict-string, so every nullable surface must
    be coerced before construction. Bug previously crashed discovery with
    ``1 validation error for Article: doi: Input should be a valid string``.
    """

    def test_publication_with_none_doi_converts_cleanly(self):
        pub = Publication(
            source="crossref", title="A paper", doi=None, abstract=None,
            year=None, venue=None, authors=[],
            external_ids={"DOI": ""},  # forces fallback PMID branch
        )
        art = pub.to_article()
        assert isinstance(art, Article)
        assert art.doi == ""
        assert art.abstract == ""
        assert art.year == ""

    def test_publication_with_partial_fields_preserves_present_data(self):
        pub = Publication(
            source="openalex", title="A paper", doi="10.1234/abc",
            abstract="Some abstract", year=2024, venue="Journal X",
            authors=["Smith J", "Doe J"],
        )
        art = pub.to_article()
        assert art.doi == "10.1234/abc"
        assert art.abstract == "Some abstract"
        assert art.year == "2024"
        assert art.journal == "Journal X"
        assert "Smith J" in art.authors

    def test_publication_with_all_optional_fields_none_does_not_raise(self):
        # Worst case: CrossRef stub with only a title.
        pub = Publication(source="doaj", title="Stub-only paper")
        art = pub.to_article()
        # All Optional fields landed as empty strings, none as None.
        assert art.doi == ""
        assert art.abstract == ""
        assert art.year == ""
        assert art.journal == "doaj"      # falls back to source when venue is None
        assert art.source == "doaj"
        # PMID gets a synthetic identifier so the article is still routable.
        assert art.pmid.startswith("doaj_")


# ─── BaseOAProvider HTTP behaviour (redirect handling) ───────────────────────

class TestBaseOAProviderRedirects:
    """Regression: every OA provider's httpx client must follow redirects.

    arXiv 301-redirects http→https; without ``follow_redirects=True`` the
    request raises and the search silently returns nothing. ``httpx.Client``
    defaults to ``follow_redirects=False`` — every BaseOAProvider subclass
    must opt in via the base-class init.
    """

    def test_arxiv_base_uses_canonical_https(self):
        from synthscholar.clients import ArxivProvider
        # Hard-coded check — historical http://export.arxiv.org/api/query
        # URL fails on the live API now (301 → https + httpx refuses to
        # follow without follow_redirects).
        assert ArxivProvider.BASE.startswith("https://"), (
            f"ArxivProvider.BASE must be https://, got {ArxivProvider.BASE}"
        )

    def test_every_oa_provider_follows_redirects(self):
        from synthscholar.clients import (
            ArxivProvider, OpenAlexProvider, EuropePMCProvider,
            CrossRefProvider, DOAJProvider, SemanticScholarProvider,
            CoreProvider, UnpaywallProvider,
        )
        for cls in (
            ArxivProvider, OpenAlexProvider, EuropePMCProvider,
            CrossRefProvider, DOAJProvider, SemanticScholarProvider,
            CoreProvider, UnpaywallProvider,
        ):
            p = cls()
            assert p._session.follow_redirects is True, (
                f"{cls.__name__}._session.follow_redirects must be True; "
                "providers that ever change URLs (http→https) will silently "
                "drop matches otherwise"
            )
