# Using this with an identity data lake

HR and this service each own part of the data. Both publish to the lake, and a separate sync or lifecycle tool reads the lake to update identity platforms.

| Data | Owner |
|---|---|
| People: name, manager, department, job, status | HR system |
| System accounts and agents: name, kind, sponsor | Your workload registry |
| Groups, and who is in them | Open Access Manager |
| Account IDs in each platform | The sync tool |

## Loading data

1. Read each full export, following `cursor` until `more` is false.
2. After that, poll `/api/v1/changes` and store the cursor with your data.
3. Repeat the full export from time to time, and treat it as the correct version.

Note the changes cursor **before** starting a full export, so nothing falls between the two. You may then see some changes twice, which is harmless if you load by ID.

`group.members_changed` lists who was added, who was removed and whose end date changed (`end_changed`). Other events say only that something changed, so read the export again for details.

**Don't rely on this route for terminations.** A lake adds delay, so send urgent disables straight to the identity platform.

## Formats

Exports use SCIM names ([RFC 7643](https://www.rfc-editor.org/rfc/rfc7643)) where the standard has them. This is an export format, not a SCIM server.

| Export | Schema |
|---|---|
| `users` | Standard User and Enterprise User, plus `urn:oam:params:scim:schemas:extension:1.0:User` for job family, level and location |
| `groups` | Standard Group, plus `urn:oam:params:scim:schemas:extension:1.0:Group` for risk and description. Members aren't included |
| `workloads` | `urn:oam:params:scim:schemas:1.0:Workload`, for system accounts and agents |
| `grants` | `urn:oam:params:scim:schemas:1.0:Grant`, one for each reason someone is in a group |

The `urn:oam:` schemas belong to this project. SCIM has no published standard for agents, or for why someone is in a group and until when.

## Suggested tables

Keep `users`, `workloads`, `groups` and `grants` as separate tables. Add these columns to each, since SCIM records only the present:

| Column | Meaning |
|---|---|
| `valid_from`, `valid_until` | When it was true |
| `recorded_at` | When the lake learned it |
| `source` | Which system said so |

Keep grants out of the groups table. Otherwise one new member rewrites the whole group.
