"""Synthetic tests for all Tier-1 collectors, edge cases, and secret redaction."""
from __future__ import annotations

from datetime import date
import io
import json
import unittest
import zipfile

from economy_hub.collectors.asia_prices import collect_china_prices, collect_taiwan_prices
from economy_hub.collectors.ecos import collect_ecos_core
from economy_hub.collectors.fred import parse_fred_csv
from economy_hub.collectors.international import collect_boj, collect_sdmx_org
from economy_hub.collectors.markets import collect_ecb, collect_twse, collect_ust
from economy_hub.collectors.wdi import collect_wdi
from economy_hub.utils import redact


class TestCollectors(unittest.TestCase):
    def test_fred_daily_missing_and_monthly_normalization(self) -> None:
        daily_csv = "observation_date,DEXKOUS\n2026-12-16,1420.1\n2026-12-17,.\n2026-12-18,1425.5\n"
        rows = parse_fred_csv(daily_csv, "DEXKOUS", freq="D", signed=False, today=date(2026, 12, 20))
        self.assertEqual(len(rows), 3)
        self.assertEqual((rows[1].period, rows[1].value, rows[1].status), ("2026-12-17", None, "missing"))

        monthly_csv = "observation_date,UNRATE\n2026-10-01,4.1\n2026-11-01,4.2\n2026-12-01,4.3\n"
        m_rows = parse_fred_csv(monthly_csv, "UNRATE", freq="M", signed=False, today=date(2026, 12, 20))
        # Dec 2026 is not yet ended as of Dec 20, so only Oct & Nov are included
        self.assertEqual([(r.period, r.value) for r in m_rows], [("2026-10", 4.1), ("2026-11", 4.2)])

        # Signed yields can be negative, unsigned FX cannot
        neg_yield = "observation_date,DGS2\n2026-12-17,-0.15\n2026-12-18,-0.10\n"
        y_rows = parse_fred_csv(neg_yield, "DGS2", freq="D", signed=True, today=date(2026, 12, 20))
        self.assertEqual(y_rows[0].value, -0.15)
        with self.assertRaises(ValueError):
            parse_fred_csv("observation_date,DEXKOUS\n2026-12-17,-1\n2026-12-18,1400\n", "DEXKOUS", freq="D", signed=False, today=date(2026, 12, 20))

    def test_ecos_core_and_secret_redaction(self) -> None:
        secret = "SUPER_SECRET_ECOS_KEY_999"
        responses = {
            "/731Y001/": {
                "StatisticSearch": {
                    "list_total_count": 2,
                    "row": [
                        {"STAT_CODE": "731Y001", "ITEM_CODE1": "0000001", "UNIT_NAME": "원", "TIME": "20261217", "DATA_VALUE": "1420.5"},
                        {"STAT_CODE": "731Y001", "ITEM_CODE1": "0000001", "UNIT_NAME": "원", "TIME": "20261218", "DATA_VALUE": "1423.0"},
                    ],
                }
            },
            "/722Y001/": {
                "StatisticSearch": {
                    "list_total_count": 2,
                    "row": [
                        {"STAT_CODE": "722Y001", "ITEM_CODE1": "0101000", "UNIT_NAME": "연%", "TIME": "20261217", "DATA_VALUE": "2.75"},
                        {"STAT_CODE": "722Y001", "ITEM_CODE1": "0101000", "UNIT_NAME": "연%", "TIME": "20261218", "DATA_VALUE": "2.75"},
                    ],
                }
            },
            "/901Y009/": {
                "StatisticSearch": {
                    "list_total_count": 2,
                    "row": [
                        {"STAT_CODE": "901Y009", "ITEM_CODE1": "0", "UNIT_NAME": "2020=100", "TIME": "202610", "DATA_VALUE": "114.2"},
                        {"STAT_CODE": "901Y009", "ITEM_CODE1": "0", "UNIT_NAME": "2020=100", "TIME": "202611", "DATA_VALUE": "114.5"},
                    ],
                }
            },
            "/901Y027/": {
                "StatisticSearch": {
                    "list_total_count": 2,
                    "row": [
                        {"STAT_CODE": "901Y027", "ITEM_CODE1": "I61BC", "ITEM_CODE2": "I28B", "UNIT_NAME": "%", "TIME": "202610", "DATA_VALUE": "2.7"},
                        {"STAT_CODE": "901Y027", "ITEM_CODE1": "I61BC", "ITEM_CODE2": "I28B", "UNIT_NAME": "%", "TIME": "202611", "DATA_VALUE": "2.8"},
                    ],
                }
            },
            "/200Y104/": {
                "StatisticSearch": {
                    "list_total_count": 2,
                    "row": [
                        {"STAT_CODE": "200Y104", "ITEM_CODE1": "1400", "UNIT_NAME": "십억원", "TIME": "2026Q2", "DATA_VALUE": "560000"},
                        {"STAT_CODE": "200Y104", "ITEM_CODE1": "1400", "UNIT_NAME": "십억원", "TIME": "2026Q3", "DATA_VALUE": "563000"},
                    ],
                }
            },
        }

        def fake_get(url: str) -> str:
            for key, payload in responses.items():
                if key in url:
                    return json.dumps(payload)
            raise AssertionError(f"Unexpected URL {url}")

        batch = collect_ecos_core(api_key=secret, today=date(2026, 12, 20), get_text=fake_get)
        self.assertEqual(len(batch.series), 5)
        self.assertEqual(len(batch.observations), 10)
        # Ensure API key is NEVER stored in series metadata
        for meta in batch.series:
            self.assertNotIn(secret, meta.source_url)

        leaked = f"HTTP 500 fetching https://ecos.bok.or.kr/api/StatisticSearch/{secret}/json/kr/1/10/731Y001/D/2026/2026/0000001"
        cleaned = redact(leaked, secrets=(secret,))
        self.assertNotIn(secret, cleaned)
        self.assertIn("***", cleaned)

    def test_markets_ecb_ust_twse(self) -> None:
        ecb_xml = b"""<gesmes:Envelope xmlns:gesmes="http://www.gesmes.org/xml/2002-08-01" xmlns="http://www.ecb.int/vocabulary/2002-08-01/eurofxref">
            <Cube><Cube time="2026-12-18"><Cube currency="USD" rate="1.05"/><Cube currency="KRW" rate="1495.2"/></Cube></Cube>
        </gesmes:Envelope>"""
        ecb_batch = collect_ecb(get_bytes=lambda _: ecb_xml)
        self.assertEqual(len(ecb_batch.observations), 2)

        ust_xml = b"""<feed xmlns:m="http://schemas.microsoft.com/ado/2007/08/dataservices/metadata" xmlns:d="http://schemas.microsoft.com/ado/2007/08/dataservices">
            <entry><content><m:properties><d:NEW_DATE>2026-12-18T00:00:00</d:NEW_DATE><d:BC_2YEAR>4.25</d:BC_2YEAR><d:BC_10YEAR>4.50</d:BC_10YEAR></m:properties></content></entry>
        </feed>"""
        ust_batch = collect_ust(today=date(2026, 12, 20), get_bytes=lambda _: ust_xml)
        self.assertEqual({o.series_id: o.value for o in ust_batch.observations}, {"UST:2YEAR": 4.25, "UST:10YEAR": 4.5})

        twse_json = json.dumps([{"Date": "1151218", "ClosingIndex": "23,120.45"}]).encode()
        twse_batch = collect_twse(get_bytes=lambda _: twse_json)
        self.assertEqual(twse_batch.observations[0].period, "2026-12-18")
        self.assertEqual(twse_batch.observations[0].value, 23120.45)

    def test_wdi_and_asia_prices(self) -> None:
        def fake_wdi(url: str) -> bytes:
            code = url.split("/indicator/")[1].split("?")[0]
            return json.dumps([
                {"pages": 1, "total": 2},
                [
                    {"countryiso3code": "KOR", "indicator": {"id": code}, "date": "2025", "value": 2.1},
                    {"countryiso3code": "USA", "indicator": {"id": code}, "date": "2025", "value": None},
                ],
            ]).encode()

        wdi_batch = collect_wdi(today=date(2026, 12, 20), get_bytes=fake_wdi)
        self.assertEqual(len(wdi_batch.series), 90)
        self.assertTrue(any(o.status == "missing" for o in wdi_batch.observations))

        # Synthetic DGBAS ODS zip
        def make_ods(title: str, val: str) -> bytes:
            xml = f"""<office:document-content xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0"
                xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0"
                xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0">
                <office:body><office:spreadsheet>
                  <table:table table:name="年增率">
                    <table:table-row><table:table-cell><text:p>{title}年增率</text:p></table:table-cell></table:table-row>
                    <table:table-row>
                      <table:table-cell><text:p>民國年</text:p></table:table-cell>
                      {"".join(f"<table:table-cell><text:p>{m}月</text:p></table:table-cell>" for m in range(1, 13))}
                    </table:table-row>
                    <table:table-row>
                      <table:table-cell><text:p>115</text:p></table:table-cell>
                      <table:table-cell><text:p>{val}</text:p></table:table-cell>
                    </table:table-row>
                  </table:table>
                </office:spreadsheet></office:body>
            </office:document-content>""".encode("utf-8")
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as zf:
                zf.writestr("content.xml", xml)
            return buf.getvalue()

        tw_batch = collect_taiwan_prices(
            get_bytes=lambda u: make_ods("消費者物價指數" if "cpispl" in u else "生產者物價指數", "1.85")
        )
        self.assertEqual(len(tw_batch.observations), 2)
        self.assertEqual(tw_batch.observations[0].period, "2026-01")

        def fake_nbs(_url: str, payload: bytes) -> bytes:
            req = json.loads(payload)
            is_cpi = req["cid"] in ("5c7452825c7c4dcba391db5ca7f335c5", "809d2522b0fe4be89142650341b19083")
            label = "居民消费价格指数 (上年同月=100)" if is_cpi else "工业生产者出厂价格指数 (上年同月=100)"
            return json.dumps({
                "success": True,
                "data": [{"code": "202611MM", "values": [{"i_showname": label, "value": "100.4"}]}],
            }).encode("utf-8")

        cn_batch = collect_china_prices(today=date(2026, 12, 20), post_json=fake_nbs)
        self.assertAlmostEqual(cn_batch.observations[0].value or 0.0, 0.4)

    def test_international_sdmx_and_boj_none_dates(self) -> None:
        def fake_imf(url: str) -> bytes:
            if "WEO" in url:
                return (
                    "COUNTRY,INDICATOR,FREQUENCY,TIME_PERIOD,OBS_VALUE,LATEST_ACTUAL_ANNUAL_DATA\n"
                    "KOR,NGDP_RPCH,A,2025,2.2,2025\n"
                    "KOR,NGDP_RPCH,A,2026,2.0,2025\n"
                ).encode()
            return (
                "COUNTRY,INDEX_TYPE,COICOP_1999,TYPE_OF_TRANSFORMATION,FREQUENCY,TIME_PERIOD,OBS_VALUE\n"
                "KOR,CPI,_T,YOY_PCH_PA_PT,M,2026-M11,2.1\n"
            ).encode()

        imf_batch = collect_sdmx_org("IMF", get_bytes=fake_imf)
        by_key = {(o.series_id, o.period): o.status for o in imf_batch.observations}
        self.assertEqual(by_key[("IMF:WEO:KOR.NGDP_RPCH.A", "2025")], "observed")
        self.assertEqual(by_key[("IMF:WEO:KOR.NGDP_RPCH.A", "2026")], "forecast")

        # BOJ: verify SURVEY_DATES=[None], VALUES=[None] does NOT crash (fixes legacy BOJ bug!)
        def fake_boj(url: str) -> bytes:
            if "db=FM01" in url:
                return json.dumps({
                    "STATUS": 200,
                    "RESULTSET": [
                        {"SERIES_CODE": "STRDCLUCON", "VALUES": {"SURVEY_DATES": [None], "VALUES": [None]}},
                    ],
                }).encode()
            if "db=FM08" in url and "FXERD01" in url:
                return json.dumps({
                    "STATUS": 200,
                    "RESULTSET": [
                        {"SERIES_CODE": "FXERD01", "VALUES": {"SURVEY_DATES": [20261218], "VALUES": [153.2]}},
                        {"SERIES_CODE": "FXERD04", "VALUES": {"SURVEY_DATES": [20261218], "VALUES": [153.5]}},
                    ],
                }).encode()
            if "db=FM08" in url and "FXERM07" in url:
                return json.dumps({
                    "STATUS": 200,
                    "RESULTSET": [
                        {"SERIES_CODE": "FXERM07", "VALUES": {"SURVEY_DATES": [202611], "VALUES": [152.1]}},
                    ],
                }).encode()
            return json.dumps({
                "STATUS": 200,
                "RESULTSET": [
                    {"SERIES_CODE": "MAM1YAM2M2MO", "VALUES": {"SURVEY_DATES": [202611], "VALUES": [1.2]}},
                    {"SERIES_CODE": "MAM1YAM3M3MO", "VALUES": {"SURVEY_DATES": [202611], "VALUES": [0.9]}},
                ],
            }).encode()

        boj_batch = collect_boj(get_bytes=fake_boj)
        self.assertEqual(len(boj_batch.observations), 5)

        # Value without a survey date must still raise ValueError
        def bad_boj(_url: str) -> bytes:
            return json.dumps({
                "STATUS": 200,
                "RESULTSET": [{"SERIES_CODE": "STRDCLUCON", "VALUES": {"SURVEY_DATES": [None], "VALUES": [0.25]}}],
            }).encode()

        with self.assertRaises(ValueError):
            collect_boj(get_bytes=bad_boj)


if __name__ == "__main__":
    unittest.main()
