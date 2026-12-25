# Isolated regressions

Run in a clean disposable Linux checkout with Python 3.12, Node 22, Git and Bash. Keep live configuration and legacy JSON files out of the working directory.

```sh
python -m pip install -r tests/requirements.txt
python -m unittest discover -s tests -p "test_*.py" -v
node tests/test_script_manager.js
npm ci --ignore-scripts --no-audit --no-fund
npm run build
```

Runtime tests use discord.py objects, temporary SQLite storage and mocked HTTP/Discord calls. They never log in or connect the bot. The script manager test executes the actual frontend in a minimal synthetic DOM. It does not verify browser styling or real Discord OAuth.

CI installs the pinned Python runtime and checks the imports. Check the unittest summary for skips. Without discord.py the runtime modules skip, and without Node the DOM test skips. The standalone Node command repeats that test. The CSS build writes an ignored file under `docs/assets`.
