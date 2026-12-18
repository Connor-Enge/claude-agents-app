# Testing a change without touching the live app

`serve-test.py` runs a working copy of the server on a test port with every file it writes kept beside the script, so the
live app's thread, queue, settings and key file are never touched.

    mkdir -p /tmp/agents-test/copy && cp tools/dev/serve-test.py /tmp/agents-test/
    cp -R server/* /tmp/agents-test/copy/ && cp launcher/vibe /tmp/agents-test/copy/vibe.py
    ZZ="zz t1" python3 /tmp/agents-test/serve-test.py /tmp/agents-test/copy 4778

- The test manager only reads and acts on agents whose name starts with `ZZ` (start them on a cheap model in a scratch folder).
  The live app ignores any agent named `zz …`.
- Background Slack checks are off unless `SLACK_LOOP=1`. Phone alerts for spending only log. Daily checks do not run.
- A test window (`VIBE_UI_TEST=1 VIBE_UI_PORT=4778`) never starts a server by itself. Stop the window before restarting the
  test server anyway.
- When you add a file the server writes, add its constant to the list in `serve-test.py`.
