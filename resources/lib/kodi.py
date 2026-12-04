"""Shared Kodi boundaries."""
import json
import re
import unicodedata

import xbmc
import xbmcgui

WORD = re.compile(r'[^\W_]+', re.UNICODE)


class RpcError(RuntimeError):
    """A Kodi RPC failed without exposing the request payload."""


def _result(method, response):
    if not isinstance(response, dict) or 'error' in response or 'result' not in response:
        raise RpcError(method)
    return response['result']


def rpc(method, **params):
    try:
        response = json.loads(xbmc.executeJSONRPC(json.dumps({
            'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params,
        })))
    except (RuntimeError, TypeError, ValueError) as error:
        raise RpcError(method) from error
    return _result(method, response)


def rpc_batch(calls):
    """Send (method, params) pairs as one JSON-RPC 2.0 batch.

    Returns one entry per call: the result, or an RpcError for a failed call. A reply that does
    not answer every request falls back to one rpc() call per entry.
    """
    if len(calls) < 2:
        return [_call(method, params) for method, params in calls]
    try:
        response = json.loads(xbmc.executeJSONRPC(json.dumps([
            {'jsonrpc': '2.0', 'id': number, 'method': method, 'params': params}
            for number, (method, params) in enumerate(calls)])))
    except (RuntimeError, TypeError, ValueError):
        response = None
    replies = {}
    if isinstance(response, list):
        replies = {row.get('id'): row for row in response if isinstance(row, dict)}
    if set(replies) != set(range(len(calls))):
        return [_call(method, params) for method, params in calls]
    results = []
    for number, (method, _) in enumerate(calls):
        try:
            results.append(_result(method, replies[number]))
        except RpcError as error:
            results.append(error)
    return results


def _call(method, params):
    try:
        return rpc(method, **params)
    except RpcError as error:
        return error


def home():
    return xbmcgui.Window(10000)


def publish(window, name, value):
    value = str(value) if value is not None else ''
    if value:
        if window.getProperty(name) != value:
            window.setProperty(name, value)
    elif window.getProperty(name):
        window.clearProperty(name)


def words(value):
    text = str(value or '')
    if text.isascii():
        # NFKD and combining marks never change ASCII text, and casefold equals lower.
        return WORD.findall(text.lower())
    text = unicodedata.normalize('NFKD', text).casefold()
    text = ''.join(char for char in text if not unicodedata.combining(char))
    return WORD.findall(text)


def positive_id(value):
    if isinstance(value, bool) or not re.fullmatch(r'[1-9][0-9]*', str(value)):
        raise ValueError('A positive database ID is required.')
    return int(value)


def join_names(value):
    return ' / '.join(str(name) for name in value if name) if isinstance(value, list) else str(value or '')
