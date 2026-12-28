import pytest

from screener import profile


def _page(industry="Software - Infrastructure", sector="Technology", cap=16821447260,
          about="<p>Netskope, Inc., a cybersecurity company, provides things.</p><p>More.</p>"):
    """The source's own shape: every value is an index into one flat list."""
    return {"type": "data", "nodes": [
        {"data": [{"session": 1}, None]},
        {"data": [{"info": 1}, {"symbol": 2, "quote": 3, "marketCap": 5}, "ntsk", {"p": 4}, 40.38, cap]},
        {"data": [{"profile": 1, "logo": 8, "description": 9},
                  {"industry": 2, "sector": 5, "founded": 7},
                  {"value": 3, "url": 4}, industry, "stocks/industry/x",
                  {"value": 6}, sector, 2012, True, about]},
    ]}


def test_reads_what_the_company_does_and_is_worth():
    assert profile.parse(_page()) == {
        "sector": "Cybersecurity", "market_cap": 16821447260.0, "price": 40.38}


@pytest.mark.parametrize("kw, expected", [
    ({"about": "<p>Makes payroll tools.</p><p>Includes cybersecurity.</p>"}, "Software - Infrastructure"),
    ({"industry": "Semiconductors"}, "Semiconductors"),       # only software is relabelled
    ({"industry": None}, "Technology"),
    ({"about": None}, "Software - Infrastructure"),
])
def test_uses_the_most_specific_name_it_can_trust(kw, expected):
    assert profile.parse(_page(**kw))["sector"] == expected


@pytest.mark.parametrize("payload", [{}, {"nodes": None}, {"nodes": [None, {"data": [1]}]},
                                     {"nodes": [{"data": [{"info": 99, "profile": -1}]}]}])
def test_an_unexpected_page_gives_nothing_rather_than_failing(payload):
    assert profile.parse(payload) == {}


def test_one_bad_company_does_not_cost_the_others(monkeypatch):
    class Reply:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return _page()

    def get(_self, url, **_kw):
        if "/bad/" in url:
            raise TimeoutError
        return Reply()
    monkeypatch.setattr(profile.requests.Session, "get", get)
    assert list(profile.fetch_profiles(["NTSK", "BAD", "CRWD"], {})) == ["NTSK", "CRWD"]
