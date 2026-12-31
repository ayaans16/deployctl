# deployctl
## Sources
- [Installing Docker Engine](https://docs.docker.com/engine/)

> [!TIP]
> Install this using Homebrew: `brew tap ayaans16/deployctl https://github.com/ayaans16/deployctl`

## How It Works
`deployctl` is a command-line interface tool that allows you to automate the deployment of your projects with little to no extra work, just providing the tool some information so it can do the heavy lifting for you.

All the work is done using two files: the standard `.env` file and a special `deployctl.conf` file in your project's root.
> [!TIP]
> Don't want to write them by hand? Run `deployctl init` in your project's root. It asks a few questions (with sensible defaults), then writes both files, locks `.env` down to owner-only permissions, and offers to add them to your `.gitignore`.

> [!NOTE]
> You can add `deployctl.conf` into `.gitignore` if you want to hide any specifics.
---
## `deployctl.conf`
```yaml
  core {
      project_name = "name"
      email_address = "your@email.com"

      setup_command = "python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt"

      start_command = "gunicorn --workers=4 --bind=0.0.0.0:8000 myapp:app"
      
      how_to_run = "docker" # only put docker or linux here

      path_for_project = "~/apps/"

      # port your app listens on inside the container (used for docker run -p PORT:PORT)
      # this should match whatever port your nginx config's proxy_pass points at
      port = 3000
  }

  lint {
      # this is the path to the folder with your unit tests
      unit_test_folder = "/path/to/tests"

      # this is the command used to run the unit tests
      # must be defined for the language you're using
      unit_test_command = "pytest"
  }

  web {
      nginx_config_filename = "nginx.conf"
      domain = "domain.com"
  }
```
- [x] Add your name and email
- [x] Add your setup and startup command
> [!WARNING]
> These are not the same. Setup will set up the environment like installing dependencies and startup will actually run your command.
- [x] Choose if you wish to Dockerize the project or want to run it in a GNU screen
- [x] Add the absolute path to your project from the root of your device/VPS
- [x] Add a port for Docker and Nginx reverse proxying
> [!IMPORTANT]
> Choosing to run your project in Docker requires you to have a Dockerfile in your project's root.
- Add your unit test folder path and unit test command
- Add the Nginx configuration filename located in root with your domain name so it can create the reverse proxy
---
## `.env`
```yaml
  # vps information
  VPS_IP=
  VPS_USER=

  # use VPS_PASSWORD for password auth, or VPS_SSH_KEY_PATH for key-based auth
  # (required for AWS EC2, which is key-only by default), set one, not both
  VPS_PASSWORD=
  VPS_SSH_KEY_PATH=
```
- Add your VPS informartion
- Add **either** the password for your VPS or the path to your private key file to access the VPS via SSH.
---
## Commands
| Command | Purpose |
| -------- | -------- |
| `deployctl init` | Interactive setup: creates `deployctl.conf` and `.env` for you |
| `deployctl deploy` | Runs the whole pipeline, with per-stage progress, timings and a summary |
| `deployctl lint` | Only runs the unit testing |
| `deployctl sync` | Pushes local files to your VPS |
| `deployctl run` | Starts the GNU screen or Docker |
| `deployctl switch` | Sends traffic to a newly started release (blue-green) |
| `deployctl health` | Health check and responsiveness on its port |
| `deployctl nginx` | Pushes the Nginx config and reloads |
| `deployctl ssl` | Runs pipeline to install certbot and generate an SSL certificate |
| `deployctl rollback` | Rolls back to the previously deployed version |
| `deployctl rollback --to <release>` | Switches to any release still on your VPS, by release id or git sha (docker mode) |
| `deployctl dashboard` | Local web dashboard with releases, logs and rollback (docker mode) |
| `deployctl history` | Lists the releases on your VPS and how each deploy ended (docker mode) |

---
## Releases (docker mode)
Every build is tagged with a release id made from the UTC time and your git commit, such as `20260102-030405-abc1234`. A `-dirty` suffix means there were uncommitted changes, and `nogit` means the project isn't a git repository.

Releases, rollbacks and deploy results are recorded on the VPS in `<path_for_project>/<project_name>.releases.jsonl`. Run `deployctl history` to see them; `*` marks what is running now. The newest 5 release images are kept and older ones are removed.

A build that fails never becomes a release, so it isn't listed.

To go back to a specific release, pass its id or git sha:

```bash
deployctl rollback --to abc1234
```

If several releases share a sha, the newest one is used.

---
## Zero-downtime deploys (blue-green)
Docker mode only. Add this to `core` in `deployctl.conf`:

```yaml
  strategy = "blue-green"   # the default is "recreate"
  standby_port = 3001       # optional, defaults to port + 1
```

Your app gets two containers, `<project>-blue` on `port` and `<project>-green` on `standby_port`. Each deploy starts the new release in the idle one, health checks it, then points nginx at it and removes the old container. If the health check fails, the new container is removed and the live one is never touched. `deployctl rollback` works the same way, so it has no downtime either.

> [!IMPORTANT]
> `nginx.conf` must `proxy_pass` to `http://127.0.0.1:<port>`. deployctl changes that port for you on the VPS.

> [!CAUTION]
> nginx has to be what serves your app. If the VPS uses another proxy, such as Caddy or Traefik, stay on `recreate`. deployctl won't retire a live container when there's no nginx site for it.

- Both ports must be free on the VPS. They are bound to `127.0.0.1`, so the app is only reachable through nginx.
- If `nginx.conf` hasn't changed, the copy on the VPS is kept, along with certbot's HTTPS settings.
- The first blue-green deploy, and any deploy where you edit `nginx.conf`, uploads it again. HTTPS can drop briefly until the `ssl` stage finishes.
- Your app should finish open requests when it receives `SIGTERM`.

---
## Dashboard
A local web page showing your releases and the running container's logs, with a rollback button. It needs extra packages, so install from a clone:

```bash
pip install -e ".[dashboard]"
```

Then run it from your project's folder, the one with `deployctl.conf` and `.env`:

```bash
deployctl dashboard
```

It listens on `127.0.0.1:8765` only; use `--port` to change the port. It isn't available through the Docker image or the Homebrew formula yet.

> [!WARNING]
> Anyone who can use your browser session on this machine can roll your app back. Don't expose the port to a network.
