"""The Gemini API key of the macOS app, kept in the user's login keychain (TSK-009.4).

From source the key is GEMINI_API_KEY in backend/.env. The app has no such file, and the data folder is no place for
a key: backups and imports copy that folder. So the app keeps it in the keychain, which macOS encrypts and carries
over with Migration Assistant, and the user sets it on the Models page.

The keychain is reached through /usr/bin/security, so the item belongs to that Apple program: the app reads it back
without a password prompt, whatever the app's own signature (it changes with every ad hoc build). The key never
appears on a command line, where other programs could see it: `security -i` reads the command that stores it from
standard input. Only a key of the characters Google uses is accepted, so it cannot break out of that command.
"""

from __future__ import annotations

import re
import subprocess
from typing import Callable

SECURITY = "/usr/bin/security"
SERVICE = "Shogai"
GEMINI = "GEMINI_API_KEY"
LABEL = "Shōgai: Gemini API key"
NOT_FOUND = 44  # security's exit status for "The specified item could not be found in the keychain."
KEY_PATTERN = re.compile(r"[A-Za-z0-9._-]{20,256}")

Runner = Callable[..., subprocess.CompletedProcess]


class KeychainError(RuntimeError):
    pass


class Keychain:
    """Generic passwords of one service in the default (login) keychain."""

    def __init__(self, service: str = SERVICE, run: Runner = subprocess.run):
        self.service = service
        self._run = run

    def _security(self, *args: str, stdin: str | None = None) -> subprocess.CompletedProcess:
        try:
            return self._run([SECURITY, *args], input=stdin, capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.SubprocessError) as exc:
            raise KeychainError(f"The keychain could not be reached ({type(exc).__name__}).") from exc

    def get(self, account: str) -> str | None:
        done = self._security("find-generic-password", "-s", self.service, "-a", account, "-w")
        if done.returncode == NOT_FOUND:
            return None
        if done.returncode != 0:
            raise KeychainError(f"Reading the keychain failed (security exit {done.returncode}).")
        return done.stdout.strip() or None

    def set(self, account: str, value: str, label: str) -> None:
        if not KEY_PATTERN.fullmatch(value):
            raise KeychainError("Refusing to store a value with characters a key does not have.")
        for part in (self.service, account, label):
            if '"' in part or "\\" in part or "\n" in part:
                raise KeychainError("Service, account and label must not contain quotes or backslashes.")
        command = f'add-generic-password -U -s "{self.service}" -a "{account}" -l "{label}" -w {value}\n'
        done = self._security("-i", stdin=command)
        # `security -i` exits with the last command's status, and says nothing when a write is redirected; so the
        # key counts as stored only once it reads back.
        if done.returncode != 0 or self.get(account) != value:
            raise KeychainError(f"Saving to the keychain failed (security exit {done.returncode}).")

    def delete(self, account: str) -> None:
        done = self._security("delete-generic-password", "-s", self.service, "-a", account)
        if done.returncode not in (0, NOT_FOUND):
            raise KeychainError(f"Removing the key from the keychain failed (security exit {done.returncode}).")


def clean_key(text: str) -> str:
    """The key as pasted, without the spaces, quotes or `GEMINI_API_KEY=` a copy may bring along."""
    key = text.strip()
    if key.startswith(f"{GEMINI}="):
        key = key[len(GEMINI) + 1:]
    key = key.strip().strip("'\"").strip()
    if not KEY_PATTERN.fullmatch(key):
        raise ValueError("That does not look like a Gemini API key: it should be one word of letters, digits and "
                         "- _ . (Google AI Studio → Get API key).")
    return key


class AppKeys:
    """The Gemini key saved in the app. One object shared by every copy of the settings, so a new key applies at once,
    without a restart."""

    def __init__(self, keychain: Keychain | None = None):
        self.keychain = keychain or Keychain()
        self.error: str | None = None
        try:
            self.gemini: str | None = self.keychain.get(GEMINI)
        except KeychainError as exc:
            self.gemini = None
            self.error = str(exc)

    def set_gemini(self, text: str) -> None:
        key = clean_key(text)
        self.keychain.set(GEMINI, key, LABEL)
        self.gemini, self.error = key, None

    def remove_gemini(self) -> None:
        self.keychain.delete(GEMINI)
        self.gemini, self.error = None, None
