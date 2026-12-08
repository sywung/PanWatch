"""台灣總經 vendor:國發會 ZIP 與期交所 VIX 文字檔解析,以及抓取流程(不碰外網)。"""

from __future__ import annotations

import io
import zipfile
from datetime import date

import pytest

from marketdata.vendors import tw_macro

SIGNAL_CSV = (
    '"Date","領先指標綜合指數","領先指標不含趨勢指數","同時指標綜合指數","同時指標不含趨勢指數",'
    '"落後指標綜合指數","落後指標不含趨勢指數","景氣對策信號綜合分數","景氣對策信號"\n'
    "202609,144.84,104.1619125,146.37,105.26,146.10,105.06,41,紅\n"
    "202610,147.68,104.6390071,149.13,105.65,149.45,105.89,40,紅\n"
    "202611,,,,,,,,\n"
)
COINCIDENT_CSV = (
    '"Date","工業生產指數(Index2021=100)","電力(企業)總用電量(十億度)","製造業銷售量指數(Index2021=100)",'
    '"批發、零售及餐飲業營業額(十億元)","工業及服務業加班工時(小時)","海關出口值(十億元)",'
    '"機械及電機設備進口值(十億元)"\n'
    "202510,120.1,15.1,110.2,2200.1,8.5,2400.00,1100.1\n"
    "202610,151.3,,,2390.87,,3090.54,1539.23\n"
)
# 期交所實際格式:Big5、Tab 分隔、第二行是虛線
VIX_TEXT = (
    "交易日期\t時間(時/分/秒/毫秒)\t臺指選擇權波動率指數\t收盤前1分鐘平均指數\r\n"
    "--------\t-------------------\t--------------------\t-------------------\r\n"
    "20261203\t13450000\t\t\t39.96\t\t39.96\r\n"
    "20261204\t13450000\t\t\t42.77\t\t42.76\r\n"
)


def _ndc_zip() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("manifest.csv", "name,schema,description\n")
        archive.writestr("schema-景氣指標與燈號.csv", "x\n")
        archive.writestr("景氣指標與燈號.csv", "﻿" + SIGNAL_CSV)
        archive.writestr("同時指標構成項目.csv", COINCIDENT_CSV)
    return buffer.getvalue()


def test_parse_ndc_zip_extracts_signal_leading_and_exports():
    obs = tw_macro.parse_ndc_zip(_ndc_zip())
    by_key = {(o.series, o.period): o for o in obs}

    signal = by_key[(tw_macro.SERIES_SIGNAL, "2026-10")]
    assert signal.value == 40 and signal.extra == {"light": "紅"}
    assert by_key[(tw_macro.SERIES_LEADING, "2026-09")].value == pytest.approx(104.1619125)
    assert by_key[(tw_macro.SERIES_EXPORTS, "2026-10")].value == pytest.approx(3090.54)
    assert by_key[(tw_macro.SERIES_EXPORTS, "2025-10")].value == pytest.approx(2400.0)
    # 尚未公布的月份(空白列)不產生觀測值
    assert not any(o.period == "2026-11" for o in obs)


def test_parse_ndc_zip_without_expected_csv_raises():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("other.csv", "a,b\n1,2\n")
    with pytest.raises(ValueError):
        tw_macro.parse_ndc_zip(buffer.getvalue())


def test_zip_member_name_repairs_cp437_mangled_utf8():
    # 國發會的 ZIP 沒設 UTF-8 旗標,Python 會用 cp437 解出亂碼檔名
    mangled = "景氣指標與燈號.csv".encode("utf-8").decode("cp437")
    info = zipfile.ZipInfo(mangled)
    info.flag_bits = 0
    assert tw_macro._zip_member_name(info) == "景氣指標與燈號.csv"


def test_parse_vix_text_reads_daily_close():
    obs = tw_macro.parse_vix_text(VIX_TEXT)
    assert [(o.period, o.value) for o in obs] == [("2026-12-03", 39.96), ("2026-12-04", 42.77)]
    assert {o.series for o in obs} == {tw_macro.SERIES_VIX}


def test_recent_months_crosses_year_boundary():
    assert tw_macro._recent_months(date(2026, 2, 5), 4) == ["202602", "202601", "202512", "202511"]


def test_fetch_ndc_uses_current_download_url_from_dataset_api(monkeypatch):
    calls = []

    def fake_get(url, **kwargs):
        calls.append(url)
        if url == tw_macro.NDC_DATASET_API:
            return {"result": {"distribution": [{"resourceFormat": "ZIP", "resourceDownloadUrl": "https://z/1.zip"}]}}
        assert url == "https://z/1.zip"
        return _ndc_zip()

    monkeypatch.setattr(tw_macro, "market_get", fake_get)
    obs = tw_macro.fetch_ndc_indicators()
    assert calls == [tw_macro.NDC_DATASET_API, "https://z/1.zip"]
    assert any(o.series == tw_macro.SERIES_SIGNAL for o in obs)


def test_fetch_ndc_raises_when_dataset_api_fails(monkeypatch):
    monkeypatch.setattr(tw_macro, "market_get", lambda url, **kwargs: None)
    with pytest.raises(RuntimeError):
        tw_macro.fetch_ndc_indicators()


def test_fetch_vix_skips_missing_months_and_decodes_big5(monkeypatch):
    def fake_get(url, **kwargs):
        if "202612" in url:
            return VIX_TEXT.encode("big5")
        return b"<html>moved</html>"  # 更早月份期交所會 302 到別頁

    monkeypatch.setattr(tw_macro, "market_get", fake_get)
    obs = tw_macro.fetch_taifex_vix(date(2026, 12, 8), months=2)
    assert len(obs) == 2


def test_fetch_vix_raises_when_nothing_available(monkeypatch):
    monkeypatch.setattr(tw_macro, "market_get", lambda url, **kwargs: None)
    with pytest.raises(RuntimeError):
        tw_macro.fetch_taifex_vix(date(2026, 12, 8), months=2)
