# Running the GitHub checks on our own machine

Every pull request and every merge gets checked: the tests, a real Docker install, and a build of the docs site. Those
checks used to run on GitHub's computers. Now they run on ours. GitHub still decides when to run them and still shows
the red or green result, it just doesn't lend us the computer.

Why bother? First, a private repo only gets so many free minutes on GitHub's machines. Second, on 2026-12-24 a failed
payment stopped every check, and that stopped Unraid's auto-deploy too, because it only follows commits that passed
(see [DEPLOY.md](../../docs/DEPLOY.md)). We tested it that day: GitHub refused a job for its own machines and accepted
the same job for a self-hosted one.

## What's here

- `Dockerfile`: the runner itself, plus the tools the checks need (ffmpeg, rsync, sqlite3, ssh, the Docker client).
- `compose.yaml`: three runners, so three jobs can go at once. One of them only does the install check, and it gets a
  Docker daemon of its own.
- `setup.sh`: builds it, signs the runners up with GitHub and starts them.

Nothing listens for connections. The runners call out to GitHub and ask for work.

## Setting it up

Ours is `cadence-ci`, a small Ubuntu VM on the ampere Proxmox host. Any Linux machine with Docker works. Get a registration token from the repo's **Settings > Actions >
Runners > New self-hosted runner** (it's the value after `--token`), or with `gh`:

```sh
gh api -X POST repos/Endermoon21/cadence/actions/runners/registration-token --jq .token
```

It lasts an hour and it's only needed once. Then, on the machine:

```sh
deploy/runner/setup.sh     # asks for the token
```

You can see the runners, `cadence-1` to `cadence-3`, on that same Runners page. They start again by themselves after
a reboot. To update them, pull the repo and run `setup.sh` again. It won't ask for a token the second time.

## Running the tests yourself

You don't have to wait for the VM. `pip install -e '.[dev,web]' pytest-xdist`, then:

```sh
pytest -n auto              # everything, one worker per core: about 3 minutes on 4 cores
pytest --lf                 # only what failed last time
pytest tests/test_web.py    # one file
```

## Pick the machine carefully

The catch is that a check runs whatever code is in the pull request, plus every package it installs. The install check
also needs a Docker daemon with full rights (`privileged`), and code that really wants out of a container like that can
get out. So give it a VM with nothing else on it, not a server that also runs your other apps.

There's a second reason. The `mark-green` job runs here too, and Unraid deploys what it marks. Whoever controls this
machine could get code onto Unraid.

**If this repo ever goes public, take the runners down first.** Anyone could open a pull request and run their code on
your machine. GitHub's own runners are free for public repos anyway.

## When something's wrong

- **Checks sit on "Queued" or "Waiting for a runner".** The machine is off, or the runners stopped. Look at
  `docker compose ps` and `docker compose logs --tail 50 runner-1` in this folder. GitHub gives up on a job after a day.
- **"not registered yet" in the logs.** Run `setup.sh`. GitHub also forgets a runner that's been offline for two weeks.
  In that case run `docker compose down`, remove that runner's volume (`cadence-runner_state-1` for
  `cadence-1`), and run `setup.sh` with a new token. Do the same if you change a runner's labels.
- **`429 Too Many Requests` from Docker Hub.** It limits anonymous downloads per address, and everything at home shares
  one. The install check asks Google's mirror of Docker Hub first (`daemon.json`), and it keeps the last base image it
  got, so this should only show up if both of those miss. Wait a few hours, then run the job again.
- **The disk is filling up.** `docker compose down`, then `docker volume rm cadence-runner_docker-data`. That's only the
  install check's cache, so the next run is just slower.
- **You want GitHub's machines back.** Set `runs-on: ubuntu-latest` in `.github/workflows/`, and put back the
  `apt-get install ffmpeg` step in `ci.yml`.
