import json
import logging

import pytest


def test_healthz_and_readyz_and_request_id_header(client, db):
    hz = client.get('/healthz')
    assert hz.status_code == 200
    assert hz.json()['status'] == 'alive'
    assert 'X-Request-ID' in hz

    rz = client.get('/readyz', HTTP_X_REQUEST_ID='req-trace-42')
    assert rz.status_code == 200
    assert rz['X-Request-ID'] == 'req-trace-42'
    body = rz.json()
    assert body['status'] == 'ready'
    assert body['database'] == 'ok'
    assert body['cache'] == 'ok'


def test_json_log_formatter_outputs_valid_json():
    from airquality.logging_utils import JsonFormatter, RequestIdFilter

    formatter = JsonFormatter()
    filt = RequestIdFilter()
    record = logging.LogRecord(
        name='airquality.test',
        level=logging.INFO,
        pathname=__file__,
        lineno=10,
        msg='Ingested %s rows',
        args=(42,),
        exc_info=None,
    )
    filt.filter(record)
    parsed = json.loads(formatter.format(record))
    assert parsed['level'] == 'INFO'
    assert parsed['message'] == 'Ingested 42 rows'
    assert 'timestamp' in parsed
    assert 'request_id' in parsed
