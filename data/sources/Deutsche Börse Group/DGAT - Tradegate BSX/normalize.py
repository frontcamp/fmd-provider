
import json
import os
import sys

# Add project root to module search path
_project_dir_abspath = os.path.dirname(os.path.abspath(__file__))
while not os.path.isdir(os.path.join(_project_dir_abspath, "libs")):
    _parent_dir_abspath = os.path.dirname(_project_dir_abspath)
    if _parent_dir_abspath == _project_dir_abspath:
        raise ImportError("Project root containing libs was not found.")
    _project_dir_abspath = _parent_dir_abspath
sys.path.insert(0, _project_dir_abspath)

from libs.normalizer import CustomNormalizer


class Normalizer(CustomNormalizer):

    def _get_script_dir_abspath(self) -> str:
        return os.path.dirname(os.path.abspath(__file__))

    def _get_yyyymmdd(self, src_file_name: str) -> bool|str:

        # Filename example:
        # DGAT-posttrade-daily-2026-09-18.json.gz

        if not src_file_name.endswith('.json.gz'):
            return False

        if src_file_name[:5] != 'DGAT-':
            return False

        src_file_name = src_file_name.removesuffix('.json.gz')
        date_part = src_file_name[-10:]
        yyyymmdd = date_part.replace('-', '')

        if len(yyyymmdd) != 8 or not yyyymmdd.isdigit():
            return False

        return yyyymmdd

    def _process_line(self, line: str) -> bool:
        if not line.strip():
            return True

        try:
            source_record = json.loads(line)
        except json.JSONDecodeError:
            return False

        if not isinstance(source_record, dict):
            return False

        message_id = source_record.get('messageId')
        rts = source_record.get('rts')
        trade_id = source_record.get('transactionIdentificationCode')
        has_message_type = message_id in ('pretrade', 'posttrade')
        has_rts_trade_fields = (
            isinstance(message_id, str) and bool(message_id)
            and type(rts) is int and rts in (1, 2)
            and isinstance(trade_id, str) and bool(trade_id)
        )

        data_format_ver = 'unknown'
        if has_message_type:
            data_format_ver = 'v1'  # before 9 Nov 2026
        elif has_rts_trade_fields:
            data_format_ver = 'v2'  # after 8 Nov 2026

        process_record = getattr(self, f'_process_record_{data_format_ver}', None)
        if not callable(process_record):
            return False
        return process_record(source_record)

    def _process_record_v1(self, source_record: dict) -> bool:
        # Data example:
        # {"messageId":"posttrade","instrumentIdentificationCode":"KYG875721634","tradingSystem":"7","mmtTradingMode":"U","mmtModificationInd":"-","tradingDateAndTime":"2026-09-18T05:30:00.478000000Z","price":47.145,"quantity":243.0,"priceCurrency":"EUR","venueOfPublication":"XCEF","priceNotation":1,"publicationDateAndTime":"2026-09-18T05:30:00.739000000Z","transactionIdentificationCode":"XGATKYG87572163420260918053000478396","venueOfExecution":"XGAT","mmtAlgoInd":"H"}

        # Data fields:
        # messageId: message type; posttrade or pretrade observed.
        # instrumentIdentificationCode: instrument identifier; 12-character ISIN.
        # tradingSystem: MMT market mechanism; 7 observed for posttrade records.
        # mmtTradingMode: MMT mode; U = unscheduled auction in posttrade records.
        # mmtModificationInd: MMT status; - = new trade, C = cancellation, A = amendment.
        # mmtAlgoInd: MMT algorithmic indicator; H = algorithmic trade, - = no flag.
        # priceNotation: 1 = monetary value, 2 = percentage.
        # quantity: traded quantity or nominal amount; numeric.
        # notionalAmount: nominal amount; present with priceNotation 2.
        # price: execution price in the units specified by priceNotation; numeric.
        # priceCurrency: price currency; EUR and other currencies observed.
        # tradingDateAndTime: execution timestamp; ISO 8601 UTC with fractional seconds.
        # publicationDateAndTime: publication timestamp; ISO 8601 UTC with fractional seconds.
        # transactionIdentificationCode: alphanumeric transaction ID, also used for cancellations.
        # venueOfExecution: execution venue MIC; XGAT or XGRM in posttrade records.
        # venueOfPublication: publication venue MIC; XCEF for new posttrade records.

        if source_record['messageId'] == 'pretrade':
            return True

        status = source_record.get('mmtModificationInd')
        currency = source_record.get('priceCurrency')
        quantity = source_record.get('quantity')
        if source_record.get('priceNotation') == 2:
            currency = 'PERC'
            if quantity is None:
                quantity = source_record.get('notionalAmount')

        return self._process_transaction(source_record, status, currency, quantity)

    def _process_record_v2(self, source_record: dict) -> bool:
        # Data example:
        # {"messageId":"XGATXS2942479044EUR6AF168748651947B","rts":2,"tradingDateAndTime":"2026-11-09T06:30:07.242000000Z","instrumentIdentificationCode":"XS2942479044","price":97.193,"priceCurrency":"EUR","priceNotation":"PERC","notionalAmount":11000.00000,"venueOfExecution":"XGAT","publicationDateAndTime":"2026-11-09T06:30:12.356000000Z","venueOfPublication":"XCEF","transactionIdentificationCode":"XGATXS294247904420261109063007242520","flags":"ALGO","tradingSystem":"OTHR"}

        # Data fields
        # messageId - message identifier, 35 characters in the inspected DGAT files.
        # rts - MiFIR reporting standard (1 = RTS 1, 2 = RTS 2).
        # instrumentIdentificationCode - instrument identifier (ISIN).
        # price - execution price in the units specified by priceNotation.
        # priceCurrency - currency of a monetary price, e.g. EUR or USD.
        # priceNotation - MONE for a monetary price, PERC for a percentage.
        # quantity - traded units for MONE.
        # notionalAmount - nominal amount read by the parser for PERC.
        # tradingDateAndTime - execution timestamp in UTC with fractional seconds.
        # publicationDateAndTime - publication timestamp in the same format.
        # transactionIdentificationCode - trade identifier used to match cancellations.
        # venueOfExecution - execution venue MIC, e.g. XGAT or XGRM.
        # venueOfPublication - publication venue MIC, XCEF in the inspected files.
        # tradingSystem - OTHR (other) in the inspected files.
        # flags - optional comma-separated flags. ALGO marks algorithmic trading and
        #         CANC cancels a trade, including when published as CANC,ALGO.
        #         AMND marks an amendment. DGAT logs amendments.

        flags = source_record.get('flags')
        if flags is not None and not isinstance(flags, str):
            return False

        trade_flags = {flag.strip() for flag in (flags or '').split(',')}
        if 'CANC' in trade_flags:
            return self._process_transaction(source_record, 'C', None, None)
        if 'AMND' in trade_flags:
            return False  # DGAT logs amendments.

        notation = source_record.get('priceNotation')
        if notation == 'PERC':
            currency = 'PERC'
            quantity = source_record.get('notionalAmount')
        elif notation == 'MONE':
            currency = source_record.get('priceCurrency')
            quantity = source_record.get('quantity')
        else:
            return False

        return self._process_transaction(source_record, '-', currency, quantity)

    def _process_transaction(self, source_record: dict, status, currency, quantity) -> bool:
        trade_id = source_record.get('transactionIdentificationCode')
        if status == 'C' and trade_id:
            self._buff_trans = [
                record for record in self._buff_trans if record['__tid'] != trade_id
            ]
            return True

        if status != '-':
            return False  # Includes amendments, which DGAT logs.

        mic = source_record.get('venueOfExecution')
        isin = source_record.get('instrumentIdentificationCode')
        trade_time = source_record.get('tradingDateAndTime')
        price = source_record.get('price')
        if (
            mic is None or isin is None or trade_time is None or price is None
            or currency is None or quantity is None or trade_id is None
        ):
            return False

        transaction = {
            'dataset': 'DGAT',
            'mic': mic,
            'isin': isin,
            'trade_time': trade_time,
            'price': price,
            'currency': currency,
            'quantity': quantity,
            'quantity_unit': '',
            '__tid': trade_id,
        }
        self._buff_trans.append(transaction)
        return True


if __name__ == '__main__':

    normalizer = Normalizer()
    normalizer.process()

    if '--hold' in sys.argv[1:]:
        input("Press Enter to exit...")
