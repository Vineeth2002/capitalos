from datetime import date

from app.data.connectors.udiff_bhavcopy import UdiffBhavcopyConnector, build_udiff_record_identifier


def build_record_identifier(isin: str, symbol: str, trad_dt: date) -> str:
    return build_udiff_record_identifier("BSE", isin, symbol, trad_dt)


class BseBhavcopyConnector(UdiffBhavcopyConnector):
    exchange = "BSE"
    provider_name = "bse_bhavcopy"