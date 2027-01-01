# Running the model service (provisional)

One program for the working path. It checks the digests of the model file and the engine, starts the pinned llama.cpp engine as its
child, answers `POST /v1/chat/completions` and stops. Python 3.12 and its standard library; nothing is installed or downloaded.

**State:** on 2026-12-31 this version ran on two rented Linux machines (Ubuntu 24.04, 16 processors) with the real model: once with the pinned engine and once with a changed build of
it that is not in this repository yet. Ready after 9 to 10 seconds; a document of about 2,400 tokens answered in 35 to 43 seconds; the longest questions, about 3,200 to 3,700 tokens, in 48 to 70. A second
program on the engine's port, a killed engine and a killed service ended as this page says. That is no `CONF-LINUX-001` and says nothing about a cluster, load or more than one answer at a time.

## Start and stop

```
PYTHONPATH=src PLANEON_SETTINGS_DIR=<folder> python3 -B -m planeon_model.service
```

SIGTERM or Ctrl-C stops it: new calls are refused, a running answer has 13 seconds, then it is cut (`CANCELLED`) and the engine ends.
If the program is killed, the engine ends by itself. The last line of the log names the exit code, the line before says why:

| Code | Last line | Then |
|---|---|---|
| 0 | `STOPPED` | |
| 64 | `SETTING_REFUSED`: a setting or a file is not as it must be; the engine did not start | correct it |
| 65 | `LISTENER_REFUSED`: somebody listens on one of the three ports | free the port |
| 66 | `LOOP_ENDED`: the engine ended by itself (`ENGINE_ENDED`), gave no answer three times in a row (`ENGINE_SILENT`), another program is on its port (`ENGINE_NOT_OURS`), Linux does not say whose the port is (`ENGINE_PORT_UNREADABLE`; a new start alone will hardly help, unless the engine ended in that very moment), or a fault of ours | start it again |

The log is lines of JSON on standard output. If nobody reads them, lines are lost and the program goes on; the next line that can be written is `LOG_LINES_LOST` with their number.

For a try without the real engine, `python3 -B tests/service/lay_out.py <new folder> [callPort healthPort]` writes a folder with a
stand-in engine, an invented model file, a fresh key (`caller-key`) and the settings. The stand-in repeats the first line of passage 1.

## Settings

`<folder>/settings.json`, one flat object. File names count from that folder. An unknown name stops the start.

| Name | Value | If absent |
|---|---|---|
| `engineFile`, `engineSha256` | the engine's program, with the right to run, and its sha256 (64 hex digits) | refused |
| `modelFile`, `modelSha256` | the GGUF file and its sha256 | refused |
| `modelName` | the name that callers send as `model` | refused |
| `callerKeyFile` | a file with 32 to 512 printable characters, closed to others; the group may read it and no more (0400, 0440, 0600, 0640) | refused |
| `threads` | 1 to 256, processors for the engine | refused |
| `callPort`, `healthPort` | 1024 to 65535 | 8468, 8469 |
| `enginePort` | 0 = a free one | 0 |
| `contextTokens` | 512 to 131072, question and answer together, for each answer. With 1024 or less every call must name its `max_completion_tokens`, whose default is 1024 | 20480 |
| `answersAtOnce` | 1 to 16; more than 1 has never been tried with the real engine and has a price, see Health | 1 |
| `listenAddress` | where calls and health listen: an address in numbers, IPv4 or IPv6, in its usual short form; no name | 127.0.0.1 |
| `tlsCertificateFile`, `tlsKeyFile` | the certificate with its chain and its key, both PEM, the key without a password and shut like `callerKeyFile`; both or neither | no TLS |

20480 holds the longest question of the working path in every script: 2,000 characters (at most 8,000 bytes), five passages of 2,048 bytes, the rule, the
template and an answer of 512 tokens are at most 19,142 tokens, because a token of this model stands for one byte at least. A question full of rare signs
can still take longer than the caller waits: then the person gets no answer, only the word that the model was not available and that they can try again.

**When a call's time is over or its caller has left,** the caller has its 504 at once and the place is free at once, but the engine does not stop in the same
moment. By its source it looks once a second whether the call is still wanted, and drops it when the batch that it computes is done: one word while it
writes, up to 512 tokens while it reads (about 10 seconds at the 49 tokens a second measured on 16 processors; calculated). The next call waits for that
within its own time. The engine never goes on until the answer would have ended.

**Any address but 127.0.0.1 needs the two files; without them the start is refused** (`SETTING_NEEDS_TLS`). With them the port for calls speaks TLS 1.3 and
nothing older, on 127.0.0.1 too. The port for health never has TLS: it listens on the same address and tells everybody who reaches it `alive`,
`ready` or why not, and nothing else. The engine stays on 127.0.0.1. Both files are read once; a new certificate needs a new start.

In a pod: `"listenAddress": "0.0.0.0", "callPort": 8443, "healthPort": 8080`.

## Health

On `healthPort`, to GET, and to HEAD with the same status and no body: `/health/live` is 200 while the program runs. `/health/ready` is 200 only after the engine gave a real answer of one
token; else 503 with `reasonCode` `BACKEND_UNAVAILABLE` or `STOPPING`. Before the first start is done it checks the model's digest,
which takes a while for a file of some gigabytes. An engine that never says it has loaded its model is not given up: live, but never ready.

After 60 seconds without an answer, and after a call that the engine failed, the program asks the engine for one token itself. The next free place is for that
question, before any caller; a call that comes meanwhile waits for it, within its own time. Only when the question fails (it has 30 seconds) does ready end,
until the engine has answered again.

- **With `answersAtOnce` 1** an answer that is still being made does not end ready: the question waits for the place, and the real engine reads a long question for
  more than a minute. **With more than 1** the question runs beside the long answer. If it is late there, the service is not ready for a time although the engine is well.
- **The engine has to read at least about 17 tokens a second** (calculated, not run): after a call that was cut it may still read 512 tokens, and the question's 30
  seconds run meanwhile. If it is slower, ready can end although the engine is well; below about 6 a second three questions in a row can fail, and the program ends
  (`ENGINE_SILENT`). Measured: 49 a second on 16 processors.
- A silent engine can stay ready for about 390 seconds after its last answer: 60, then a call without a time of its own with its 300, then the question's 30.

## A call

Headers: `Planeon-Workload-Token` (the key; provisional, until the check of the program's own token is there), `Planeon-Request-Id`
(`[a-z][a-z0-9._-]{0,127}`, not one that is still running), and if the caller has a limit `Planeon-Time-Left-Ms` (1 to 600000). The own limit
is 300 seconds. Body, answer and errors: CON-MODEL-001, v1alpha1. Not served, each `UNSUPPORTED_CAPABILITY`: streams, tools, `json_schema`.
One call more than `answersAtOnce` gets 429; there is no queue. A caller must keep its side of the connection open until the answer is there: one that
closes it, even only for sending, counts as gone and its call is ended. If the caller's machine or the network vanishes without closing it, nobody tells the
service: the call keeps its place to its answer or to the end of its time (at most 180 seconds with the execution plane's task service, whose `model_seconds` is 180; 300 without a limit), and new calls get 429 meanwhile
(read in the code, no test). Bytes behind the body are thrown away.

An answer in which the model writes `<think>` or `</think>` is not given out: 500 `INTERNAL_ERROR`, and `ANSWER_REFUSED` in the log. A document that
holds these words can cause this; the same question will most likely get the same end again.

How question and passages become messages, and which passages an answer names: `tests/service/prompt-cases.json`.

## What it does and does not protect

- A text in a message never becomes a control token of the model, so a document cannot pass itself off as a message of the system.
  **The model can still follow a command that stands in a document.** What an answer may do or show has to be decided elsewhere.
- A number in an answer says which passage the model named, not that the passage says so. **A passage can also imitate another one:** a line `[2]`
  in the text of passage 1 looks to the model like the start of passage 2, and what follows can then be named as document 2.
- The digest of the model is taken first, that of the engine directly before its start. What stays open: a change of the engine's file in the moment
  between, and of the model's file until the engine has read it. Whoever can write these files must be trusted.
- Only the engine's program file is checked. Libraries that it would load from beside it are not; the pinned build has none of its own
  (`BUILD_SHARED_LIBS=OFF`).
- With TLS the caller can check whom it talks to. The service knows its callers only by the one key: it asks for no certificate of theirs, though
  CON-MODEL-001 wants mutual TLS. That is still to come.
- The first line and all headers of a request have at most 65,536 bytes together, on both ports; above that 431, before any key is looked at.
- Each port holds 64 connections, and a request has 10 seconds to arrive, the TLS handshake included. Whoever can reach the port for calls and opens 64
  connections in silence shuts the others out for 10 seconds, and can do it again; only a closed network holds against that. Health has 64 places of its own.
- The log holds ids, times, counts and ends; no text, key, path or word of the engine. The engine's own output is thrown away.
- Each start gives the engine a new key, in its environment and not among its options. Before a call's text goes to the engine, the program on its port
  must refuse a wrong key and take the right one. If it takes the wrong one or refuses the right one, the call gets 503 and the program ends (`ENGINE_NOT_OURS`); if
  it says anything else, the call gets 503 and the program goes on. Nothing of the text is sent in either case. This keeps
  out a wrong or a second engine, also one that comes later. **It does not keep out a program that is made to deceive:** that can give the expected answers.
- The pinned engine does not keep one connection from the refusal to the text (`READY` with `"oneConnection": false`, seen on 2026-12-31). So the key alone does not show
  that the text goes to the program that refused the wrong one. **On Linux the service therefore looks whose the port is,** for every connection to the engine and before
  the first byte goes over it: each socket that listens on that port, on any address, must be held by the engine's own process, by `/proc/net/tcp`, `/proc/net/tcp6` and
  `/proc/<process>/fd`. Another listener ends the program (`ENGINE_NOT_OURS`); tables that cannot be read end it too (`ENGINE_PORT_UNREADABLE`).
  **The price:** any program on the machine or in the pod, of any user, ends the service when it listens on the same port number, even by accident and even at another address where it
  could never get the text; with a fixed `enginePort` each new start too, as long as it is there.
- **What that look does not cover:** a program that takes the port and leaves it again between the connection and the look, or joins between two looks and leaves before
  the next; a rule of the network (address translation, eBPF) that leads the connection elsewhere; root, and a program of the same user that takes over the engine itself or its open files; every system but Linux, where nobody looks (`READY` with
  `"portOwnerChecked": false`). Tried on Linux with the real engine on 2026-12-31; its cost has not been measured.
- Each spelling of a control word in a text costs the engine one question of its own. A text made of nothing else makes thousands, all within the
  caller's time.

## Tests

- `python3 -B -m unittest discover -s tests/service`: the rules for texts, settings, a call's body, the proof of the engine, the owner of its port, the
  limit for a head and the log. No port, no program.
- `python3 -B -m unittest discover -s tests/service_ports` (over a minute): the program itself with a stand-in engine. It opens ports on this machine and
  calls `openssl` for an invented certificate. The official check gives no port, so it does not run these; a native Linux run has to.
