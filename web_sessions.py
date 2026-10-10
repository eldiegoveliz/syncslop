"""Short-lived dashboard sessions issued by an enrolled local companion."""
import hashlib
import hmac
from http.cookies import CookieError, SimpleCookie
import secrets
import threading
import time


class SessionError(ValueError):
    pass


class WebSessions:
    def __init__(self, devices):
        self.devices = devices
        self.lock = threading.RLock()
        self.tickets = {}
        self.sessions = {}

    @staticmethod
    def digest(value):
        return hashlib.sha256(value.encode()).hexdigest()

    def prune(self):
        now = time.time()
        self.tickets = {key: value for key, value in self.tickets.items() if value['expires_at'] > now}
        self.sessions = {key: value for key, value in self.sessions.items() if value['expires_at'] > now}

    def ticket(self, token, address):
        device = self.devices.authenticate(token, address)
        with self.lock:
            self.prune()
            self.tickets = {key: value for key, value in self.tickets.items() if value['device'] != device}
            ticket = secrets.token_urlsafe(32)
            self.tickets[self.digest(ticket)] = {'device': device, 'address': address,
                'credential': self.digest(token), 'expires_at': time.time() + 180}
            return {'ticket': ticket, 'expires_at': time.time() + 180}

    def redeem(self, ticket, address):
        if not isinstance(ticket, str) or not 20 <= len(ticket) <= 100:
            raise SessionError('Open the dashboard from your Syncslop companion')
        with self.lock:
            self.prune()
            key = self.digest(ticket)
            value = self.tickets.get(key)
            if not value or value['address'] != address:
                raise SessionError('Dashboard link expired. Open it from Syncslop again.')
            if self.devices.credentials.get(value['device']) != value['credential']:
                raise SessionError('Device pairing changed')
            del self.tickets[key]
            session = secrets.token_urlsafe(32)
            value = {**value, 'expires_at': time.time() + 1800, 'csrf': secrets.token_urlsafe(24)}
            self.sessions[self.digest(session)] = value
            while len(self.sessions) > 32:
                self.sessions.pop(next(iter(self.sessions)))
            return session, self.public(value)

    @staticmethod
    def public(value):
        return {'authenticated': True, 'device': value['device'],
                'expires_at': value['expires_at'], 'csrf': value['csrf']}

    def require(self, cookie, address, csrf=None, write=False):
        if not cookie or len(cookie) > 4096:
            raise SessionError('Open the dashboard from your Syncslop companion to make changes')
        parsed = SimpleCookie()
        try:
            parsed.load(cookie)
            token = parsed['syncslop_session'].value
        except (CookieError, KeyError):
            raise SessionError('Dashboard login required')
        with self.lock:
            self.prune()
            value = self.sessions.get(self.digest(token))
            if not value or value['address'] != address or self.devices.credentials.get(value['device']) != value['credential']:
                raise SessionError('Dashboard session expired. Open it from Syncslop again.')
            if write and (not isinstance(csrf, str) or not hmac.compare_digest(value['csrf'], csrf)):
                raise SessionError('Refresh the dashboard before making changes')
            return self.public(value)

    def logout(self, cookie, address, csrf):
        self.require(cookie, address, csrf, True)
        parsed = SimpleCookie(cookie)
        with self.lock:
            self.sessions.pop(self.digest(parsed['syncslop_session'].value), None)
