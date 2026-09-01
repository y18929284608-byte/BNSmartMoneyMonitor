# Run As Service

## macOS `launchd`

Template file:

- `deploy/launchd/com.example.smartmoney.plist`

Before installing, replace these placeholders in the plist:

- `__LABEL__`
- `__PROJECT_ROOT__`
- `__PYTHON_BIN__`

### Install

```bash
mkdir -p ~/Library/LaunchAgents
cp deploy/launchd/com.example.smartmoney.plist ~/Library/LaunchAgents/com.example.smartmoney.plist
launchctl bootout gui/$(id -u) ~/Library/LaunchAgents/com.example.smartmoney.plist 2>/dev/null || true
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.example.smartmoney.plist
launchctl enable gui/$(id -u)/com.example.smartmoney
launchctl kickstart -k gui/$(id -u)/com.example.smartmoney
```

### Check Status

```bash
launchctl print gui/$(id -u)/com.example.smartmoney
```

### Stop

```bash
launchctl bootout gui/$(id -u) ~/Library/LaunchAgents/com.example.smartmoney.plist
```

### Restart After Config Change

```bash
cp deploy/launchd/com.example.smartmoney.plist ~/Library/LaunchAgents/com.example.smartmoney.plist
launchctl bootout gui/$(id -u) ~/Library/LaunchAgents/com.example.smartmoney.plist 2>/dev/null || true
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.example.smartmoney.plist
launchctl kickstart -k gui/$(id -u)/com.example.smartmoney
```

### Logs

Application logs:

- `logs/scheduler.log`
- `logs/collector.log`
- `logs/web.log`

`launchd` stdout/stderr:

- `logs/launchd.stdout.log`
- `logs/launchd.stderr.log`

Dashboard URL:

- `http://127.0.0.1:8765`

## Linux `systemd`

Template file:

- `deploy/systemd/smartmoney.service`

Before installing, replace:

- `User=CHANGE_ME`
- `/opt/smartmoney` with your actual project directory

### Install

```bash
sudo cp deploy/systemd/smartmoney.service /etc/systemd/system/smartmoney.service
sudo systemctl daemon-reload
sudo systemctl enable smartmoney.service
sudo systemctl restart smartmoney.service
```

### Check Status

```bash
sudo systemctl status smartmoney.service
```

### Logs

```bash
sudo journalctl -u smartmoney.service -f
```

## Notes

- The service runs `smart_signal.scheduler`. The dashboard and price stream stay with the scheduler, while each collector cycle runs in an isolated child process so a Playwright timeout can terminate the entire browser process group without taking down the dashboard.
- The collector opens at most `--concurrency` Binance pages per run and reuses them for overview API requests. It must not navigate a fresh full page for every symbol.
- Completed symbols are persisted incrementally. Inspect `collection_run` and `collection_symbol_result` to distinguish running, completed, partial, cancelled, and interrupted cycles.
- A `partial` full-market run can be operationally healthy when its unsuccessful symbols all contain Binance's successful null response (`success: true, data: null`). Treat transport/timeouts separately from unavailable upstream coverage.
- Scheduler shutdown cancels and reaps the active collector process group before exit. If process inspection shows a collector whose parent is PID `1`, treat it as an orphan from an older deployment and stop it before restarting the service.
- The scheduler also starts the Binance Futures all-market bookTicker websocket stream by default and writes the latest snapshot to `data/futures_price_snapshot.json`.
- Open-interest collection is provider-based and disabled by default. Use `--open-interest-provider binance` only after confirming Binance `fapi` REST access is stable in the deployment environment.
- `--no-align-to-interval` is intentional here: after a reboot or crash, the process comes back immediately and then scheduler handles the next 5-minute cadence.
- Ensure `.tmp/` and `logs/` exist and that the service user can write to them.
- For public repositories, keep only template service files under version control. Put machine-specific copies in `~/Library/LaunchAgents/` or another local-only path.
