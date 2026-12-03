# ArmME (FSK) for Home Assistant

Custom Home Assistant integration for **FSK Electronics ArmME** alarm panels (based on [RenierM26/fsk_armme](https://github.com/RenierM26/fsk_armme) with extensive reliability, responsiveness, and diagnostics improvements).

## Key Improvements
- **Resilient networking & retries:** 30s request timeout, automatic HTTP socket pool reset on timeouts/network errors, retries with 1.5s backoff (with `start_session` inside the retry loop), 3-poll transient failure tolerance, and outage polling backoff (2m) with automatic recovery.
- **Automatic token-expiry recovery:** Automatically falls back to `login_password()` whenever `refresh()` fails with `ArmMEAuthError` (e.g. 7-day refresh token expiry) before raising `ConfigEntryAuthFailed`.
- **Non-blocking shutdown & lock timeouts:** 6s timeout on `close_connection()`, 15s lock acquisition timeout, and non-blocking `async_shutdown()` so a stuck command cannot freeze polling or prevent Home Assistant from reloading the integration.
- **Command priority & single-session refresh:** User commands (Arm/Disarm/Zone Bypass) take priority over background polls and fetch updated state inside the same open session.
- **Diagnostics & health entities:** Downloadable redacted diagnostics (`diagnostics.py`), zone `bypassed` attributes, communicator I/O binary sensors, and always-available `consecutive_failures` / `last_successful_poll` diagnostic sensors.

## Installation

### Via HACS (Custom Repository)
1. In Home Assistant, open **HACS → Integrations**.
2. Click the three-dot menu (**⋮**) in the top right → **Custom repositories**.
3. Add your GitHub repository URL and select category **Integration**.
4. Search for **ArmME**, click **Download**, and **Restart Home Assistant**.

### Manual Installation
1. Copy `custom_components/fsk_armme` into `<HA_CONFIG>/custom_components/fsk_armme`.
2. **Restart Home Assistant**.
3. Go to **Settings → Devices & Services → Add Integration → ArmME**.

## Running Tests
```bash
python3 -m unittest discover -s tests -v
```
