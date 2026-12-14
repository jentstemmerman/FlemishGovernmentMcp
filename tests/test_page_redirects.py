import io
import sys
import unittest
import urllib.error
from email.message import Message
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import analyze_url


def address(ip):
    return [(None, None, None, None, (ip, 443))]


class Response(io.BytesIO):
    def __init__(self):
        super().__init__(b'<html><p>Board members</p></html>')
        self.headers = Message()
        self.headers['Content-Type'] = 'text/html; charset=utf-8'


class RedirectTests(unittest.TestCase):
    def test_follow_public_redirect(self):
        redirect = urllib.error.HTTPError('https://a.example', 301, 'Moved', {'Location': 'https://b.example/board'}, None)
        with patch.object(analyze_url.socket, 'getaddrinfo', return_value=address('8.8.8.8')), \
             patch.object(analyze_url.urllib.request, 'build_opener') as opener:
            opener.return_value.open.side_effect = [redirect, Response()]
            self.assertEqual(analyze_url.fetch_page('https://a.example'), 'Board members')
            self.assertEqual(opener.return_value.open.call_count, 2)

    def test_reject_redirect_to_private_ip(self):
        redirect = urllib.error.HTTPError('https://a.example', 302, 'Moved', {'Location': 'http://127.0.0.1/admin'}, None)
        with patch.object(analyze_url.socket, 'getaddrinfo', side_effect=[address('8.8.8.8'), address('127.0.0.1')]), \
             patch.object(analyze_url.urllib.request, 'build_opener') as opener:
            opener.return_value.open.side_effect = redirect
            with self.assertRaises(ValueError):
                analyze_url.fetch_page('https://a.example')
            self.assertEqual(opener.return_value.open.call_count, 1)


if __name__ == '__main__':
    unittest.main()
