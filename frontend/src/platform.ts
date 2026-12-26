// The computer the UI runs on: the Mac app and the Ubuntu app show the same pages.

export const IS_MAC = /Mac|iPhone|iPad/.test(navigator.userAgent);
/** "this Mac" or "this computer". */
export const THIS_COMPUTER = IS_MAC ? "this Mac" : "this computer";
/** Where the app keeps the Gemini key (backend/shogai/keychain.py). */
export const KEY_STORE = IS_MAC ? "this Mac's keychain" : "this computer's keyring";
