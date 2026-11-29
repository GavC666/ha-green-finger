"""Species search: one request per search, paging ("show more"), common-name fallback, readable errors."""
from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.green_finger.const import DOMAIN, SUBENTRY_PLANT
from custom_components.green_finger.manager import SEARCH_FETCH, SEARCH_MAX, SEARCH_PAGE
from custom_components.green_finger.openplantbook import OpenPlantbookRateLimit


def _hit(pid: str, display: str | None = None) -> dict:
    return {"pid": pid, "display_pid": display or pid.title(), "alias": pid}


class FakeClient:
    """Counts the requests the integration makes; pages like OpenPlantbook (default 20 per page)."""

    def __init__(self, hits: dict) -> None:
        self.hits = hits
        self.search_calls: list[str] = []
        self.pages: list[tuple[str, int, int | None]] = []
        self.detail_calls: list[str] = []

    async def async_validate(self) -> None:
        return None

    async def async_search(self, text: str, offset: int = 0, limit: int | None = None) -> tuple[list[dict], int]:
        self.search_calls.append(text.lower())
        self.pages.append((text.lower(), offset, limit))
        result = self.hits.get(text.lower(), [])
        if isinstance(result, Exception):
            raise result
        return result[offset:offset + (limit or 20)], len(result)

    async def async_detail(self, pid: str) -> dict:
        self.detail_calls.append(pid)
        return {"pid": pid, "display_pid": pid.title(), "watering": "Water weekly."}


async def _setup(hass: HomeAssistant, fake: FakeClient) -> None:
    entry = MockConfigEntry(domain=DOMAIN, data={"client_id": "a", "client_secret": "b"})
    entry.add_to_hass(hass)
    with patch("custom_components.green_finger.OpenPlantbookClient", lambda *a, **k: fake):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()


async def _search(hass: HomeAssistant, query: str, offset: int | None = None) -> dict:
    data = {"query": query} if offset is None else {"query": query, "offset": offset}
    return await hass.services.async_call(DOMAIN, "search_species", data, blocking=True, return_response=True)


def _many(n: int) -> list[dict]:
    return [_hit(f"phalaenopsis 'cultivar {i:03d}'") for i in range(n)]


async def test_search_makes_one_request_and_no_detail_requests(hass: HomeAssistant) -> None:
    fake = FakeClient({"ficus": [_hit("ficus benjamina"), _hit("ficus elastica")]})
    await _setup(hass, fake)
    result = await _search(hass, "ficus")
    assert [r["pid"] for r in result["results"]] == ["ficus benjamina", "ficus elastica"]
    assert result["note"] is None
    assert (result["offset"], result["total"], result["more"], result["capped"]) == (0, 2, False, False)
    assert fake.pages == [("ficus", 0, SEARCH_FETCH)]
    assert fake.detail_calls == []


async def test_same_search_is_served_from_the_cache(hass: HomeAssistant) -> None:
    fake = FakeClient({"ficus": [_hit("ficus benjamina")]})
    await _setup(hass, fake)
    await _search(hass, "ficus")
    await _search(hass, "Ficus")
    assert fake.search_calls == ["ficus"]


async def test_common_name_falls_back_to_gbif_genera(hass: HomeAssistant) -> None:
    fake = FakeClient({
        "tagetes": [_hit("tagetes patula")],
        "calendula": [_hit("calendula officinalis")],
    })
    await _setup(hass, fake)
    with patch(
        "custom_components.green_finger.manager.async_common_name_genera",
        AsyncMock(return_value=["Tagetes", "Calendula"]),
    ):
        result = await _search(hass, "marigold")
    assert [(r["pid"], r["via"]) for r in result["results"]] == [
        ("tagetes patula", "Tagetes"), ("calendula officinalis", "Calendula"),
    ]
    assert "marigold" in result["note"] and "GBIF" in result["note"]
    assert fake.search_calls == ["marigold", "tagetes", "calendula"]
    assert fake.detail_calls == []


async def test_no_match_anywhere(hass: HomeAssistant) -> None:
    fake = FakeClient({})
    await _setup(hass, fake)
    with patch("custom_components.green_finger.manager.async_common_name_genera", AsyncMock(return_value=[])):
        result = await _search(hass, "zzzzzz")
    assert result == {"results": [], "note": None, "offset": 0, "total": 0, "more": False, "capped": False}


async def test_rate_limit_gives_a_readable_error(hass: HomeAssistant) -> None:
    fake = FakeClient({"ficus": OpenPlantbookRateLimit(42)})
    await _setup(hass, fake)
    with pytest.raises(ServiceValidationError) as err:
        await _search(hass, "ficus")
    assert err.value.translation_key == "rate_limited"
    assert err.value.translation_placeholders == {"seconds": "42"}


async def test_show_more_pages_through_the_first_request_without_asking_again(hass: HomeAssistant) -> None:
    fake = FakeClient({"phalaenopsis": _many(40)})
    await _setup(hass, fake)
    first = await _search(hass, "phalaenopsis")
    assert len(first["results"]) == SEARCH_PAGE
    assert (first["total"], first["more"]) == (40, True)
    second = await _search(hass, "phalaenopsis", SEARCH_PAGE)
    assert second["offset"] == SEARCH_PAGE
    assert second["results"][0]["pid"] == "phalaenopsis 'cultivar 012'"
    last = await _search(hass, "phalaenopsis", 36)
    assert [r["pid"] for r in last["results"]][-1] == "phalaenopsis 'cultivar 039'"
    assert (len(last["results"]), last["more"]) == (4, False)
    assert fake.pages == [("phalaenopsis", 0, SEARCH_FETCH)], "show more must come from the cache"


async def test_show_more_fetches_the_next_batch_when_the_first_runs_out(hass: HomeAssistant) -> None:
    fake = FakeClient({"phalaenopsis": _many(SEARCH_FETCH + 30)})
    await _setup(hass, fake)
    first = await _search(hass, "phalaenopsis")
    assert first["total"] == SEARCH_FETCH + 30
    page = await _search(hass, "phalaenopsis", SEARCH_FETCH - 2)
    assert [r["pid"] for r in page["results"]][:3] == [
        f"phalaenopsis 'cultivar {i:03d}'" for i in range(SEARCH_FETCH - 2, SEARCH_FETCH + 1)
    ]
    assert page["more"] is True
    assert fake.pages == [("phalaenopsis", 0, SEARCH_FETCH), ("phalaenopsis", SEARCH_FETCH, SEARCH_FETCH)]


async def test_very_long_lists_stop_at_the_maximum(hass: HomeAssistant) -> None:
    fake = FakeClient({"phalaenopsis": _many(SEARCH_MAX + 50)})
    await _setup(hass, fake)
    first = await _search(hass, "phalaenopsis")
    assert (first["total"], first["capped"]) == (SEARCH_MAX, True)
    last = await _search(hass, "phalaenopsis", SEARCH_MAX - SEARCH_PAGE)
    assert len(last["results"]) == SEARCH_PAGE
    assert last["more"] is False
    beyond = await _search(hass, "phalaenopsis", SEARCH_MAX)
    assert (beyond["results"], beyond["more"]) == ([], False)
    assert all(offset < SEARCH_MAX for _, offset, _ in fake.pages)


async def test_common_name_results_page_too(hass: HomeAssistant) -> None:
    fake = FakeClient({"tagetes": [_hit(f"tagetes {i}") for i in range(30)]})
    await _setup(hass, fake)
    with patch(
        "custom_components.green_finger.manager.async_common_name_genera", AsyncMock(return_value=["Tagetes"]),
    ):
        first = await _search(hass, "marigold")
        second = await _search(hass, "marigold", SEARCH_PAGE)
    assert (first["total"], first["more"]) == (30, True)
    assert second["results"][0]["via"] == "Tagetes"
    assert fake.pages == [("marigold", 0, SEARCH_FETCH), ("tagetes", 0, SEARCH_FETCH)]


async def test_config_flow_offers_more_results(hass: HomeAssistant) -> None:
    fake = FakeClient({"phalaenopsis": _many(30)})
    entry = MockConfigEntry(domain=DOMAIN, data={"client_id": "a", "client_secret": "b"})
    entry.add_to_hass(hass)

    def options(res: dict) -> list[str]:
        sel = next(iter(res["data_schema"].schema.values()))
        return [o["value"] for o in sel.config["options"]]

    with patch("custom_components.green_finger.OpenPlantbookClient", lambda *a, **k: fake):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        result = await hass.config_entries.subentries.async_init(
            (entry.entry_id, SUBENTRY_PLANT), context={"source": "user"},
        )
        result = await hass.config_entries.subentries.async_configure(result["flow_id"], {"query": "phalaenopsis"})
        assert result["step_id"] == "pick"
        assert len(options(result)) == SEARCH_PAGE + 2
        assert options(result)[-2:] == ["__more__", "__none__"]
        result = await hass.config_entries.subentries.async_configure(result["flow_id"], {"species": "__more__"})
        assert result["step_id"] == "pick"
        assert len(options(result)) == 2 * SEARCH_PAGE + 2
        result = await hass.config_entries.subentries.async_configure(result["flow_id"], {"species": "__more__"})
        assert "__more__" not in options(result)
        assert options(result)[-1] == "__none__"
        assert len(options(result)) == 30 + 1
    assert fake.pages == [("phalaenopsis", 0, SEARCH_FETCH)]
