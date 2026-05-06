"""Regression tests for IRI minting under dirty real-world inputs.

These guard against the class of bugs that took down the Oxigraph push
in v0.0.10:

* synthetic non-numeric PMIDs from non-PubMed providers (DOAJ, bioRxiv,
  OpenAlex) being shoved into a ``https://pubmed.ncbi.nlm.nih.gov/<x>/``
  URL — produces IRIs with spaces / slashes / colons that pyoxigraph
  rejects.
* DOIs that already arrived URL-form, contain spaces, or carry illegal
  IRI characters.
* ``review_id`` strings that are bare IDs (no scheme) — strict RDF
  parsers reject these as relative IRIs.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from rdflib import Graph, URIRef

from synthscholar.ontology.namespaces import (
    _INVALID_IRI_CHARS_RE,
    _NUMERIC_PMID_RE,
    article_uri,
    review_uri,
)


# ── article_uri ─────────────────────────────────────────────────────────


def _article(**fields):
    """Minimal duck-typed Article (article_uri only uses pmid/doi/title)."""
    fields.setdefault("pmid", None)
    fields.setdefault("doi", None)
    fields.setdefault("title", None)
    return SimpleNamespace(**fields)


@pytest.mark.parametrize(
    "pmid",
    [
        "12345678",
        "1",
        "999999999",
    ],
)
def test_article_uri_uses_pubmed_for_numeric_pmid(pmid):
    uri = article_uri(_article(pmid=pmid))
    assert str(uri) == f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/"


@pytest.mark.parametrize(
    "synthetic_pmid",
    [
        "doaj_Current Status of Clinical Gen",  # the real prod failure
        "biorxiv_10.1101/2024.01.01.000000",
        "openalex_W123456789",
        "  ",  # whitespace-only
        "abc-def",
    ],
)
def test_article_uri_rejects_non_numeric_pmid(synthetic_pmid):
    """Non-numeric PMIDs must NOT produce a pubmed.ncbi URL."""
    uri = article_uri(_article(pmid=synthetic_pmid, title="x"))
    assert "pubmed.ncbi.nlm.nih.gov" not in str(uri), (
        f"Synthetic PMID {synthetic_pmid!r} leaked into a PubMed URL: {uri}"
    )
    # Whatever fallback we picked must be a valid IRI.
    assert not _INVALID_IRI_CHARS_RE.search(str(uri))


def test_article_uri_doi_is_percent_encoded():
    uri = article_uri(_article(doi="10.1234/has space"))
    s = str(uri)
    assert s.startswith("https://doi.org/")
    assert " " not in s
    assert "%20" in s


@pytest.mark.parametrize(
    "raw_doi",
    [
        "https://doi.org/10.1234/abcd",
        "http://doi.org/10.1234/abcd",
        "doi:10.1234/abcd",
        "10.1234/abcd",
    ],
)
def test_article_uri_doi_strips_url_prefix(raw_doi):
    uri = article_uri(_article(doi=raw_doi))
    assert str(uri) == "https://doi.org/10.1234/abcd"


def test_article_uri_falls_back_to_urn_when_no_id():
    uri = article_uri(_article(title="Some title"))
    assert str(uri).startswith("urn:slr:article:")


def test_article_uri_always_returns_iri_safe_string():
    """Adversarial fuzz — anything we mint must round-trip through rdflib
    cleanly (otherwise pyoxigraph's stricter IRI parser will reject it
    when we serialise the graph)."""
    dirty_inputs = [
        _article(pmid="doaj_Spaces are bad", title="t"),
        _article(doi="10.1234/<>weird|chars"),
        _article(doi="10.1234/has\nnewline"),
        _article(pmid="not a pmid", doi="https://doi.org/10.5/ok"),
        _article(pmid="", doi="", title=""),  # all empty → uuid fallback
        _article(),  # nothing at all
    ]
    g = Graph()
    for art in dirty_inputs:
        uri = article_uri(art)
        assert isinstance(uri, URIRef)
        assert not _INVALID_IRI_CHARS_RE.search(str(uri)), str(uri)
        # rdflib accepts this; the real proof is pyoxigraph parses the TTL.
        g.add((uri, URIRef("urn:test:p"), URIRef("urn:test:o")))
    ttl = g.serialize(format="turtle")
    # Must round-trip through pyoxigraph without "No scheme found in
    # absolute IRI" or "does not look like a valid URI" errors.
    pyoxi = pytest.importorskip("pyoxigraph")
    store = pyoxi.Store()
    store.bulk_load(ttl.encode("utf-8"), pyoxi.RdfFormat.TURTLE)


# ── review_uri ──────────────────────────────────────────────────────────


def test_review_uri_wraps_bare_id_in_urn():
    p = SimpleNamespace(review_id="review_0001_20260505234027")
    uri = review_uri(p)
    assert str(uri) == "urn:synthscholar:review:review_0001_20260505234027"


@pytest.mark.parametrize(
    "absolute",
    [
        "http://example.org/r/1",
        "https://brainkb.org/synthscholar/reviews/r1",
        "urn:uuid:11111111-1111-1111-1111-111111111111",
        "doi:10.1234/abcd",
    ],
)
def test_review_uri_passes_absolute_iris_through(absolute):
    p = SimpleNamespace(review_id=absolute)
    assert str(review_uri(p)) == absolute


def test_review_uri_mints_uuid_when_missing():
    p = SimpleNamespace(review_id="")
    uri = review_uri(p)
    assert str(uri).startswith("urn:uuid:")


def test_review_uri_round_trips_through_pyoxigraph():
    """The motivating bug — a bare review_id must serialise to a TTL that
    pyoxigraph's strict parser accepts."""
    p = SimpleNamespace(review_id="review_xyz")
    g = Graph()
    g.add((review_uri(p), URIRef("urn:test:p"), URIRef("urn:test:o")))
    ttl = g.serialize(format="turtle")
    pyoxi = pytest.importorskip("pyoxigraph")
    store = pyoxi.Store()
    store.bulk_load(ttl.encode("utf-8"), pyoxi.RdfFormat.TURTLE)


# ── regex sanity ────────────────────────────────────────────────────────


def test_numeric_pmid_re_matches_real_pmids_only():
    assert _NUMERIC_PMID_RE.match("12345")
    assert not _NUMERIC_PMID_RE.match("doaj_x")
    assert not _NUMERIC_PMID_RE.match("123 456")
    assert not _NUMERIC_PMID_RE.match("")


def test_invalid_iri_chars_re_catches_bad_chars():
    assert _INVALID_IRI_CHARS_RE.search("https://x/has space/")
    assert _INVALID_IRI_CHARS_RE.search("https://x/<bracket>")
    assert _INVALID_IRI_CHARS_RE.search("https://x/has\nnewline")
    assert not _INVALID_IRI_CHARS_RE.search("https://pubmed.ncbi.nlm.nih.gov/12345/")
    assert not _INVALID_IRI_CHARS_RE.search("urn:uuid:abc-123")
