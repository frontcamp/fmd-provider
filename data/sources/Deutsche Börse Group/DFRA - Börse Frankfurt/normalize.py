
import json
import os
import re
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
        # DFRA-posttrade-daily-2026-09-18.json.gz

        if not src_file_name.endswith('.json.gz'):
            return False

        if src_file_name[:5] != 'DFRA-':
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
        # {"messageId":"posttrade","instrumentIdentificationCode":"SE0000108656","tradingSystem":"9","mmtTradingMode":"U","mmtModificationInd":"-","mmtPubModeDefReason":"-","tradingDateAndTime":"2026-09-18T06:00:03.007066917Z","price":8.934,"quantity":15.0,"priceCurrency":"EUR","venueOfPublication":"XCEF","priceNotation":1,"publicationDateAndTime":"2026-09-18T06:00:03.014895000Z","transactionIdentificationCode":"3000000000000000076460178971120300706691700000000001","venueOfExecution":"FRAB","notionalCurrency":"EUR","mmtAlgoInd":"H"}

        # Data fields:
        # messageId: message type; posttrade or pretrade observed.
        # instrumentIdentificationCode: instrument identifier; 12-character ISIN.
        # tradingSystem: MMT market mechanism; 9 observed for posttrade records.
        # mmtTradingMode: MMT mode; U = unscheduled auction, I = intraday auction.
        # mmtModificationInd: MMT status; - = new trade, C = cancellation, A = amendment.
        # mmtPubModeDefReason: MMT publication delay reason; - = immediate publication.
        # mmtAlgoInd: MMT algorithmic indicator; H = algorithmic trade, - = no flag.
        # priceNotation: 1 = monetary value, 2 = percentage.
        # quantity: traded quantity or nominal amount; numeric.
        # notionalAmount: nominal amount; present with priceNotation 2.
        # price: execution price in the units specified by priceNotation; numeric.
        # priceCurrency: price currency; e.g. EUR, USD, GBP, CHF.
        # notionalCurrency: nominal currency; e.g. EUR, USD, GBP, CHF.
        # tradingDateAndTime: execution timestamp; ISO 8601 UTC with fractional seconds.
        # publicationDateAndTime: publication timestamp; ISO 8601 UTC with fractional seconds.
        # transactionIdentificationCode: transaction ID; numeric string, also used for cancellations.
        # venueOfExecution: execution venue MIC; FRAA, FRAB, FRAS observed for posttrade.
        # venueOfPublication: publication venue MIC; XCEF in DFRA records.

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
        # {"messageId":"FRABDE000A2GSB86EUR6AF16F7E86436318","rts":2,"tradingDateAndTime":"2026-11-09T07:00:14.710500828Z","instrumentIdentificationCode":"DE000A2GSB86","price":8.85,"priceCurrency":"EUR","priceNotation":"PERC","notionalAmount":15000,"notionalCurrency":"EUR","venueOfExecution":"FRAB","publicationDateAndTime":"2026-11-09T07:00:14.713059000Z","venueOfPublication":"XCEF","transactionIdentificationCode":"3000000000000000152020179420761471050082800000000001","tradingSystem":"OTHR"}

        # Data fields
        # messageId - message identifier, 35 characters in the inspected DFRA files.
        #             It contains the execution MIC and ISIN in its first 16 characters.
        # rts - MiFIR reporting standard (1 = RTS 1, 2 = RTS 2).
        # instrumentIdentificationCode - instrument identifier (ISIN). If empty, the
        #                                parser checks the ISIN from messageId.
        # price - execution price in the units specified by priceNotation.
        # priceCurrency - currency of a monetary price, e.g. EUR or USD.
        # priceNotation - MONE for a monetary price, PERC for a percentage.
        # quantity - traded units for MONE. A zero value records a price without turnover.
        # notionalAmount - nominal amount read by the parser for PERC.
        # notionalCurrency - currency of the nominal amount.
        # tradingDateAndTime - execution timestamp in UTC with fractional seconds.
        # publicationDateAndTime - publication timestamp in the same format.
        # transactionIdentificationCode - trade identifier used to match cancellations
        #                                 and amendments.
        # venueOfExecution - execution venue MIC, e.g. FRAA, FRAB or FRAS.
        # venueOfPublication - publication venue MIC, XCEF in the inspected files.
        # tradingSystem - OTHR (other) in the inspected files.
        # flags - optional comma-separated flags. ALGO marks algorithmic trading,
        #         CANC cancels a trade and AMND replaces a trade by identifier.

        flags = source_record.get('flags')
        if flags is not None and not isinstance(flags, str):
            return False

        trade_flags = {flag.strip() for flag in (flags or '').split(',')}
        if 'CANC' in trade_flags:
            return self._process_transaction(source_record, 'C', None, None)

        notation = source_record.get('priceNotation')
        if notation == 'PERC':
            currency = 'PERC'
            quantity = source_record.get('notionalAmount')
            trade_time = source_record.get('tradingDateAndTime')
            trade_id = source_record['transactionIdentificationCode']
            if (
                'quantity' not in source_record and 'notionalAmount' not in source_record
                and isinstance(trade_time, str)
                and '2026-11-09' <= trade_time[:10] <= '2026-11-13'
                and len(trade_id) == 52 and trade_id.isdecimal()
                and trade_id.endswith('0000000000')
            ):
                # The first v2 exports omitted zero nominal amounts for prices without turnover.
                quantity = 0
        elif notation == 'MONE':
            currency = source_record.get('priceCurrency')
            quantity = source_record.get('quantity')
        else:
            return False

        if not source_record.get('instrumentIdentificationCode'):
            isin = self._recover_v2_isin(source_record)
            if isin is None:
                return False
            source_record = dict(source_record, instrumentIdentificationCode=isin)

        status = 'A' if 'AMND' in trade_flags else '-'
        return self._process_transaction(source_record, status, currency, quantity)

    @staticmethod
    def _recover_v2_isin(source_record: dict) -> str | None:
        message_id = source_record['messageId']
        mic = source_record.get('venueOfExecution')
        if (
            not isinstance(mic, str) or len(mic) != 4
            or len(message_id) != 35 or not message_id.startswith(mic)
        ):
            return None

        isin = message_id[4:16]
        if re.fullmatch(r'[A-Z]{2}[A-Z0-9]{9}[0-9]', isin) is None:
            return None

        digits = ''.join(char if char.isdigit() else str(ord(char) - 55) for char in isin)
        checksum = 0
        for index, digit in enumerate(reversed(digits)):
            value = int(digit) * (1 + index % 2)
            checksum += value // 10 + value % 10
        return isin if checksum % 10 == 0 else None


    def _process_transaction(self, source_record: dict, status, currency, quantity) -> bool:
        trade_id = source_record.get('transactionIdentificationCode')
        if status == 'C' and trade_id:
            self._buff_trans = [
                record for record in self._buff_trans if record['__tid'] != trade_id
            ]
            return True

        if status not in ('-', 'A'):
            return False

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
            'dataset': 'DFRA',
            'mic': mic,
            'isin': isin,
            'trade_time': trade_time,
            'price': price,
            'currency': currency,
            'quantity': quantity,
            'quantity_unit': '',
            '__tid': trade_id,
        }
        if status == 'A':
            self._buff_trans = [
                record for record in self._buff_trans if record['__tid'] != trade_id
            ]
        self._buff_trans.append(transaction)
        return True


if __name__ == '__main__':

    normalizer = Normalizer()
    normalizer.process()

    if '--hold' in sys.argv[1:]:
        input("Press Enter to exit...")
