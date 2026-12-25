# Agent Failover Harness

This harness moves running AI agents from my laptop to the cloud after the laptop sleeps, crashes or loses power.
I built it with Claude Code. I tested it with five chat agents that I started at the AgentVerse Winterhack in December 2026.
The [write up](https://jyeh2.github.io/projects/posts/2026-12-agent-failover.html) has the full story.

I put the laptop to sleep with all five agents live. The cloud server started them 31 seconds after the sleep signal.

| Time | Event |
|---|---|
| 3:38:50 | Linux sends the sleep signal |
| 3:39:10 | The laptop goes to sleep |
| **3:39:21** | **The cloud server starts all five agents** |

![Status output with all five agents on the cloud](docs/status-after-sleep.png)

The harness also answered 12 of 12 unfinished requests after a simulated sleep, power loss and crash.

## How it works

- `harness/supervisor.py` runs on both machines. It starts agents, restarts crashed ones and listens for the Linux sleep signal.
- `harness/elf_worker.py` wraps one agent. It saves the agent's memory and unanswered messages each time either one changes.
- `harness/store.py` keeps the checkpoints in a folder or a Google Cloud Storage bucket. Each agent has one owner, and the owner must keep renewing a lease. Another machine takes the agent over after the lease expires. The store refuses saves from the old owner.

## Try it offline

Practice mode uses a pretend marketplace and pretend AI, so it needs no accounts. It needs Linux with systemd and Python 3.11 or newer.

```sh
python3 -m venv .venv && .venv/bin/pip install -r elves/requirements.txt
cd harness
../.venv/bin/python supervisor.py cloud  --store /tmp/elves                # terminal 1
../.venv/bin/python supervisor.py laptop --store /tmp/elves --agent all    # terminal 2
../.venv/bin/python chat.py --store /tmp/elves shelf "image agent"         # terminal 3
```

Press Ctrl+C in terminal 2. The agents move to terminal 1, and `chat.py --store /tmp/elves shelf "test 1"` still knows the shortlist.

## Tests

```sh
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest elves/tests
cd harness
../.venv/bin/python demo_all.py           # five agents, three failures
../.venv/bin/python test_store.py /tmp/s  # takeovers and stale saves; also accepts gs://bucket
```

`demo.py` reads the public marketplace catalog. `test_messaging.py` adds two throwaway agents to the public Almanac.

## Run it live

1. Copy `elves/.env.example` to `elves/.env` and set your own seeds on both machines.
2. Create a private bucket, and give the VM's service account access to that bucket only.
3. Install `harness/elf-supervisor.service` on the VM.
4. Run `harness/to_laptop.sh` to bring the agents to the laptop.

Each agent needs a mailbox on Agentverse. Checkpoints contain what people say to the agents, so keep the bucket private.

## The agents

- **Shelf** searches the marketplace and tests a listing.
- **Audition** tries several agents on one task and returns the best answer.
- **Glue** chains up to five agents toward one goal.
- **Pitch** turns notes into a hackathon submission.
- **Watcher** checks which agents are up.

## Limits

- The 31 seconds comes from one test, and no agent had a request in progress during it.
- The laptop lost its connection before it could hand the agents over, so the cloud waited for the lease to expire. A rehearsal with a simulated signal took about one second.
- An interrupted job starts over, so a person may see the same progress message twice.
- The harness runs these five agents and one scanning job. Another kind of agent needs its own adapter in `elf_worker.py`.
