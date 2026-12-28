# Open Access Manager

Decides who belongs to which group, and why. It covers people, system accounts and AI agents.

A group is a named set of members. It holds no permissions itself: each system that reads the groups decides what a group may do there, for example by giving it a role.

- **Time-bound membership:** add people, system accounts, agents or other groups for a day, a week, 30 days or until a date. Access ends by itself. You can extend it or start it later, and the home page lists what ends soon
- **Groups you manage:** one page with every group you own, maintain or created
- **Membership reviews:** every group shows when its members were last reviewed and by whom. Owners choose **Mark as reviewed** after checking them
- **Rule-based membership:** people join and leave as their job changes, with rules such as "direct reports of X", "job family Y at level 6 or above" or "department A"
- **Owners and maintainers** for each group, held by people or by other groups
- **Exclusions** that always win
- **High-risk groups** where everyone added needs an end date
- **A reason for every membership**, plus an append-only audit log

It needs only PostgreSQL. It doesn't sign users in to your apps or write to identity platforms. Other tools read its results through an API.

> **Status: early proof of concept.** Sign-in is a development mode with **no passwords**: anyone who can reach the app can act as anyone. Don't put real data in it or expose it to a network.

## Try it

### In GitHub Codespaces

1. On the branch you want to try, choose **Code → Codespaces → Create codespace**.
2. Wait a few minutes for the first start. The app opens by itself; if it doesn't, use the **Ports** tab to open port 8000.
3. Choose the person marked **Admin**.

If something goes wrong, the logs are in `~/.oam`. You can also run `pytest` in the terminal.

Leave port 8000 set to **Private**, because sign-in has no passwords. Delete the codespace when you're done at <https://github.com/codespaces>.

### On your own machine

You need Docker.

```sh
./setup.sh            # creates .env with random secrets
docker compose up --build
```

Open <http://localhost:8000> and choose the person marked **Admin**. The sample company has 200 made-up people and 5 agents and system accounts.

To remove everything, including the data: `docker compose down --volumes`

## Give someone access for a limited time

1. Open a group and choose **Add members**. You can also choose **Give access** on the home page or on a person's page.
2. Choose one or more people, system accounts or agents.
3. Under **How long?**, choose today only, 1 week, 30 days, 90 days or a date. 30 days is the default.

Their time left shows next to their name, with **Change end date** beside it. The group's **Time-limited** filter lists everyone whose access will end.

Other systems can do the same with `POST /api/v1/groups/{id}/members` and `PUT /api/v1/assignments/{id}/end-date`.

## How it works

Changes save immediately and queue a job. A background worker recalculates the affected groups and records the differences.

| | |
|---|---|
| **Final members** | (rule matches + valid named members + nested members) − exclusions |
| **Leavers and end dates** | Take effect at once, even if the worker is behind |
| **Large removals** | Held until an owner approves, if more than 10 members and 20% of a group would go |
| **High-risk groups** | A second person approves rules, and named members need an end date |
| **Rehires** | Start clean: named access and ownership don't come back |

Rules match people only. Add system accounts and agents by name.

## Who can do what

| | Owner | Maintainer | Everyone signed in |
|---|---|---|---|
| See groups and members | Yes | Yes | Yes |
| Add, extend or remove members, add exclusions | Yes | Yes | No |
| Change rules, nest groups, lift exclusions, change owners, mark members as reviewed, archive | Yes | No | No |

Members of the `oam-admins` group can manage every group, and only they can create one.

## Connecting other systems

These use `Authorization: Bearer $OAM_SERVICE_TOKEN`. Interactive API docs are at `/docs`.

| Endpoint | Purpose |
|---|---|
| `POST /api/v1/identities/import` | Load people, system accounts and agents from HR or a data lake |
| `GET /api/v1/changes?after=CURSOR` | Follow changes in order |
| `GET /api/v1/export/{users,workloads,groups,grants}` | Full export in SCIM form |

See [docs/data-lake.md](docs/data-lake.md) for formats and how to load them into an identity data lake.

## Settings

| Variable | Meaning |
|---|---|
| `OAM_DATABASE_URL` | PostgreSQL connection |
| `OAM_AUTH_MODE` | Must be `dev` for now |
| `OAM_SECRET_KEY` | Signs sessions; at least 32 characters |
| `OAM_SERVICE_TOKEN` | For other systems; at least 32 characters. Leave empty to turn those endpoints off |
| `OAM_GUARD_MIN`, `OAM_GUARD_PERCENT` | When to hold large removals. Defaults: 10 and 20 |

## Development

```sh
pip install -e ".[dev]"
export OAM_TEST_DATABASE_URL=postgresql://postgres:postgres@localhost/oam_test
pytest
ruff check . && ruff format --check .
```

Tests erase the database they use, so its name must contain `test`.

## Not built yet

- Sign-in through an identity provider (OIDC)
- Access requests and periodic access reviews
- Stopping agents automatically when their sponsor leaves. They're listed under **Needs attention** for now
- Approval when a maintainer or owner adds themselves to a group

## License

Apache 2.0
