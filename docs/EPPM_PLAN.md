# P6 EPPM backend: implementation plan

Status (2026-11-27): built and released. 3.0.0 shipped milestones 1 to 6 (configuration and Test connection,
SQL and REST pull, local edits, push, server scheduling), 3.1.0 added `p6_eppm_discard` and
`p6_update_activities`. 3.4.0 adds `schedule=True` on the push (with `new_data_date` and `pull_after`, after a
push whose calls all succeeded, under the same confirmation) and the proxy of a server profile (the Windows or
environment proxy by default, no proxy, or a proxy URL of the profile with an optional Basic proxy user;
`p6mcp/eppm/proxy.py`). Not built from this plan: a pull by REST object reads alone (the REST route needs the XER
export), UDF edits in EPPM mode, and anything that waits for a real server (D1, OAuth on OCI, DACS prefix, a real
company proxy). Oracle's Release 25 and Release 26 REST references have since been reviewed against the
implementation. That review does not establish compatibility with every EPPM deployment or release. The live
integration check described below was against one private P6 EPPM 25.12 server only. The sections below keep the
plan as agreed; where they differ from the code,
the code and the milestone notes in section 9 win.

Plan agreed on 2026-11-24 (decisions D2 to D7 in section 10; D1 waits for a real server). Milestone 0 ran on a private test
server (P6 EPPM 25.12, SQL Server 2022, WebLogic 14.1.2, synthetic project DEMO-SS225) on 2026-11-24: the
measured facts are in section 13 and the sections below are corrected from them.

## 1. Goal

Let MCP for Primavera P6 work on projects of a live **P6 EPPM** server (on premises or hosted by Oracle on OCI),
with the same tools as for a P6 Professional standalone database, and with edits that reach EPPM only after the
user approves them.

User decisions behind this plan (2026-11-24):

- Hosting is not known in advance: the backend must work on premises and on OCI.
- Access: a REST API account, and a read-only SQL account when one can be obtained.
- Version 1 reads and writes.
- Writes are made **locally first**; an approved push sends them to the EPPM server.
- Implemented directly in this repository (the product), not in the MCP_P6 dev server first.

## 2. Model: pull, edit locally, push

```
EPPM server                         this PC (P6 MCP)

PMDB (Oracle / SQL Server)  ==> SQL, read only ==>  pull ==> working copy (SQLite, P6 tables)
REST API /p6ws/restapi      ==> REST read      ==>            |  every existing read tool
                                                              |  existing write tools (dry run + token)
                                                              v
                                                    pending changes = edit log entries
REST API                    <== push (dry run, conflict check, apply)
REST job service            <== schedule (optional, after a push)
```

1. **Pull** copies one project (and optionally its baseline) into a local SQLite *working copy* with P6's table
   names, exactly like XER mode builds its store (`p6mcp/xerstore.py`). Every read tool then runs unchanged.
2. **Local edits** go through the existing write tools and their two-step flow. They change the working copy
   only. Each confirmed write already produces edit log entries (`operation`, `table`, `keys`, `before`, `after`):
   these are the pending changes.
3. **Push** turns the pending changes into REST calls, checks each one against the live server value
   (conflict), shows the plan, and applies it only after the user's explicit yes (same dry run and
   `confirmation_token` flow, plus a `confirmation_text`).
4. **Schedule** (optional) runs EPPM's own scheduler on the project through the REST job service, then a new
   pull brings back the dates. This replaces "press F9 in P6" in EPPM mode.

Why not write SQL into the PMDB: EPPM's business rules, security and application caches are bypassed and Oracle
does not support it. The SQL account is used for reads only.

## 3. Read routes

SQL and REST can fill the same working copy. The pull picks SQL when a SQL connection is configured and tested,
else it uses REST. The REST route currently needs the main project's XER export endpoint to be available and
usable.

### 3.1 SQL route (preferred when available)

- The PMDB uses the same tables and columns as the standalone database (TASK, TASKPRED, PROJWBS, CALENDAR,
  TASKRSRC, RSRC, ROLES, ACTVTYPE, ACTVCODE, TASKACTV, UDFTYPE, UDFVALUE, UDFCODE, PROJPROP, PREFER...), so
  the copy is a row copy per table, filtered by project, with type conversion (dates to P6's text format,
  numbers, BLOB/CLOB text through `_blob_text`).
- On premises: a read-only database account created by the DBA. On OCI: DACS, read-only SQL meant for
  integrations, reached through an IPSec tunnel and Oracle Net with an integration account from Oracle; the
  tables are synonyms named `T6_<table>` (a `table_prefix` setting), and PREFER, SETTINGS, ADMIN_CONFIG,
  PUBUSER are not granted (PREFER then gets the XER mode defaults). OCI also offers the Primavera Data Service,
  JSON SELECT queries over HTTPS (`/pds/rest-service/dataservice/...`, Basic auth): a possible SQL route
  without a tunnel, to evaluate in the spike.
- Drivers: `oracledb` (thin mode, pure Python, no Oracle client install) for Oracle; `pymssql` for SQL Server
  (a wheel, no ODBC driver; measured on the test server, decision D3).
- The copy is exact for every column the tools read, so the CPM engine sees what EPPM stores. Measured: the
  EPPM 25.12 TASK table has every column of the standalone TASK plus 19 EPPM columns (risk dates, work package,
  review status), and `task_id` equals the REST Activity ObjectId.
- **Schedule options are not in the PMDB**: PROJPROP has no rows and there is no SCHEDOPTIONS table. Both
  routes read them from REST `GET /scheduleOptions` (32 fields) and write them to PROJPROP 'scheduling'.
- Security: SQL ignores EPPM's OBS. A project may be pulled only when the REST user can read it (the pull
  asks the REST API first), so the MCP never shows more than the user sees in EPPM.

### 3.2 REST route (requires XER export for the main project)

The implemented route exports the main project as XER, then reads schedule options and rebuilds a baseline, when
present, from REST objects. A pull built from REST object reads alone is not implemented.

- **XER export over REST** (documented in Release 25 and 26: `POST /export/exportXERProject` with
  `{FileType: "XER", ProjectObjectId: [..]}`). The tested deployment returned the XER directly in the POST
  response. The product does not currently implement a follow-up `/export/downloadFiles` flow, so availability
  and response behavior on other releases or differently configured deployments remain unverified. The returned
  XER goes through the code XER mode already uses
  (`_xer_read_meta`, `xerstore` table build, SCHEDOPTIONS to PROJPROP), so calendars, schedule options, float
  paths and every column come exactly as P6 exports them, with no field mapping. Oracle also recommends Export
  for large volumes, because plain reads have no paging. Measured on 25.12: the answer is the XER itself in
  the POST response (no download step), labelled `text/xml` although it starts with `ERMHDR`, 178 KB in 0.3 s
  for 214 activities; `task_id` equals the ObjectId; it has **no SCHEDOPTIONS table** (schedule options come
  from REST, as for the SQL route) and no activity code or UDF table when the project has none.
- **REST object reads**: currently used to read schedule options and rebuild the selected baseline, when present,
  with explicit `Fields=` lists and a mapping in `p6mcp/eppm/mapping.py` from REST fields, units and enum text to
  P6 table columns and codes, for example "Finish to Start" to `PR_FS`. The implemented pull does not build
  the main project from object reads alone.
- Facts from the Release 25 REST reference: `Fields=` must list every field; `Filter=` uses `:eq:`, `:gt:`,
  `:like:`, `:and:`, `:or:` (for example `ProjectObjectId :eq: 4711`); there is no limit, offset or page
  parameter, so REST object reads used by the baseline builder are scoped to the selected objects and sorted on
  the client (Oracle warns that `OrderBy` may misbehave). Enums are readable text ("Finish to
  Start", "Start Milestone", "Fixed Units/Time", "As Late As Possible"), mapped to P6 codes.
- Settled by the spike: durations and lags are in **hours** (equal to the stored hour columns on every pair);
  activity dates are the wall clock of the PMDB without an offset (`2026-10-26T08:00:00`), while
  `LastUpdateDate`, `LastScheduleDate` and `CreateDate` carry the server's offset (`-08:00`); numbers arrive as
  JSON strings (`"80.0"`) and are converted; `Lag` comes as `"0.0"`.
- Calendars: the 25.12 `calendar` object does not list `StandardWorkWeek` or `HolidayOrExceptions`, so an
  object-read pull cannot rebuild working time. Calendars come from the XER export (CALENDAR with
  `clndr_data`) or SQL; a pull by object reads alone is not enough for the engine.
- Still open: `ActualUnits` = regular + overtime (P6 stores `act_reg_qty` and `act_ot_qty` apart), whether
  `/scheduleOptions` differs per user (one row came back for the project, with `UserObjectId`).

### 3.3 Working copy

- File: `%LOCALAPPDATA%\P6MCP\eppm\<profile>\<project id>.db`, plus `pull.json` (server, route, pull time,
  server `LastUpdateDate` per pulled object, the pulled value of every column a push may change).
- Ids are the EPPM ObjectIds (SQL `task_id` = REST Activity ObjectId), so a pending change names the server
  object directly. Rows created locally (a new relationship) get ids from a local range that cannot collide
  with server ObjectIds: the pull seeds NEXTKEY at `LOCAL_ID_BASE` for every table a local write may insert
  into, so `_next_key` (which never goes below MAX(id)+1) hands out local ids above it. The push maps each
  local id to the ObjectId the server returns.
- PREFER gets the minimal row XER mode writes (`xerstore._support_tables`), or the server's PREFER values by
  SQL.
- The schema gate: the working copy has its own fingerprint, recognised as writable by an `eppm` flag in the
  store (no `trusted_schemas` step for the user).
- PM.exe check, P6 triggers and REFRDEL do not apply to the working copy. Local backups (before each local
  write) and `p6_restore_backup` still work on the working copy.
- A new pull of a project with pending changes is refused unless `discard_pending=True` (the tool is marked
  destructive; there is no confirmation text, the client asks the user first).

## 4. Push

### 4.1 Pending changes

- Source: the confirmed edit log entries of the working copy made after its pull and not yet pushed, minus
  the ones a local restore undid (`_undone_fn`).
- Net change per server object and field: the first `before`, the last `after`; a field set back to its
  pulled value drops out; an object created then deleted locally drops out.
- Supported: WBS nodes (adding with `p6_create_wbs`, renaming, recoding, reordering and moving with
  `p6_update_wbs`, deleting an empty node with `p6_delete_wbs`, see 15), activity fields written by
  `p6_update_activities`, creating activities (`p6_add_activities`, with their WBS), moving activities to
  another WBS (`p6_move_activities`), deleting an activity (`p6_delete_activity`), relationships (add, update,
  delete), assignment units (`p6_update_assignments`), adding an assignment (`p6_add_assignments`), deleting
  one (`p6_delete_assignments`) and swapping the resource or role of an existing assignment (`new_resource` /
  `new_role`, mapped to an `update` of TASKRSRC). Activity UDF values are not: the UDF tools are outside
  `server.EPPM_EDIT_TOOLS` until their REST calls are checked on a server.
- Refused in EPPM mode (the tools stay listed only for the standalone database): `p6_update_activity_codes`,
  `p6_import_xer`, `p6_create_eps`, `p6_delete_project`, `p6_set_schedule_options` (until the REST schedule
  options object is confirmed), `p6_backup_database` of the server (local backups only). See 14 for what was
  added and verified on a live server on 2026-12-23.

### 4.2 Conflict check

For each pending change, read the live server object (REST, the same `Fields=`):

- live value equals the pulled value: safe to apply;
- live value already equals the local `after`: nothing to send (reported as already done);
- anything else: **conflict**, reported with the pulled, live and local values; the push is refused while any
  conflict remains (the user re-pulls, or drops the local change).

`LastUpdateDate` (on Activity, Relationship, ResourceAssignment, UDFValue, ScheduleOptions, and filterable)
is the fast first test: one read per object type with `LastUpdateDate:gt:'<pull stamp>'` finds the objects
changed on the server since the pull; the field comparison decides. Measured filter forms: `'2026-11-24'`,
`'2026-11-24T08:02:03'` and `'2026-11-24 08:02:03'` work; a value with an offset is refused (400), so the
pull keeps the largest `LastUpdateDate` it read with its offset removed (server wall clock, whole seconds).
**The server has no optimistic lock**: a PUT carrying an out-of-date `LastUpdateDate` is accepted without a
word (measured), so the conflict check is entirely client side. A change made on the server between the
check and the apply cannot be excluded; the apply re-reads each object just before its call to keep that
window short.

### 4.3 Apply

- Verbs (measured on 25.12): POST creates (JSON array of objects), PUT updates (array of objects with ObjectId
  and the changed fields only; answer `true`),
  DELETE takes `ObjectId=1,2,3` in the query string (answer `true`). A PUT of RemainingDuration on a not
  started activity also moves PlannedDuration (P6's rule) and moves no date until a schedule run. Relationships need
  `PredecessorActivityObjectId` and `SuccessorActivityObjectId`. A new activity is posted with `ProjectObjectId`,
  `WBSObjectId`, `Id`, `Name`, `Type`, `CalendarObjectId`, `PlannedDuration`, `RemainingDuration`,
  `DurationType`, `PercentCompleteType` and `PhysicalPercentComplete`; the server ObjectId of a created object
  is stored in the manifest `id_map` (`TABLE:local -> server ObjectId`) so later changes and later pushes use
  the server id (see 14).
- Create response compatibility: the Release 25 OpenAPI describes a single string ObjectId, while Release 26
  describes an array of strings. The private 25.12 deployment returned an array. The push accepts either a
  non-empty scalar string or a one-item array and refuses an ambiguous response. Tests cover both documented
  shapes and the false boolean update response. No live Release 26 server has been tested.
- Export response compatibility: the Release 25 and 26 OpenAPI describe HTTP 201 for a successful XER export.
  The private 25.12 deployment returned HTTP 200 with an XER body. The pull accepts both statuses and validates
  that the body has an XER ERMHDR header. No live Release 26 server has been tested.
- REST has no transaction across calls. So the dry run checks everything first (mapping, conflicts, user
  rights by a read of each object), and the apply sends the calls in a fixed order: relationship deletes,
  assignment deletes, WBS creates, activity updates, activity creates, relationship creates, relationship
  updates, assignment creates, assignment updates, WBS updates, activity deletes, WBS deletes (a created WBS
  node is on the server before the activities and child nodes that point to it; a WBS node is deleted after
  its children, its activities and the nodes moved out of it; a created activity is on the server before the
  relationships and assignments that point to it), grouped per object type and verb where the API takes
  arrays. WBS deletes are ordered descendants first whatever the order of the pending list.
- The first failed call stops the push. A push journal (`push_<ts>.jsonl` beside the working copy) records
  each applied change, so the result says exactly what reached the server and a new push resumes with the rest.
- After an apply: the pushed entries are marked in the journal, the edit log gets a `push_eppm` entry, and the
  result tells the user that EPPM must be scheduled (or offers `schedule=True`).

### 4.4 Schedule on the server

- Optional `p6_eppm_schedule(project)` (and `schedule=True` on the push): `POST /job/schedule` with
  `{ProjectObjectId: [..], NewDataDate?}`, then `GET /job/readJobStatus?JobId=` until a recognized final status,
  then a new pull so the tools read EPPM's own dates. `NewDataDate` is passed only when the user asks for a new
  data date. Oracle documents an optional `Timeout` request field in seconds. The product does not send it and
  instead stops local polling after 900 seconds. On the private 25.12 deployment, the POST answered a list,
  `[{"JobId": "1:21", "JobStatus": "Pending"}]`; `readJobStatus` answered
  `{"JobStatus": "Complete"}` (5 s for 214 activities); `POST /job/readJobLog` with `[{"JobId": ..}]` returned
  P6's scheduling log as text (settings, open ends, loops, out of sequence, critical count, finish). The Release
  25 and 26 OpenAPI declare `readJobStatus` as an array of `ReadJobLogResponse` objects containing `JobLog`,
  which does not describe the status object observed on 25.12. The client only treats a recognized success status
  as scheduled. An unknown status or a response containing only `JobLog` does not trigger a pull. No live
  Release 26 job service has been tested. After a confirmed server schedule, P6's early and late dates, total and
  free float equalled this server's engine dates on every activity of the test project (0 differences on 214).
- The `stale` and `edited_since_last_schedule` logic keeps working on the working copy; after a server
  schedule and a pull, the project is no longer stale.

## 5. New and changed tools

| Tool | Kind | What it does |
|---|---|---|
| `p6_eppm_projects` | read, open world | Projects the REST user can read on the server (Project ID, name, EPS, data date, last schedule, pulled or not). |
| `p6_eppm_pull` | write (local), open world | Pulls one project (and its baseline when asked) into the working copy; refuses over pending changes unless `discard_pending=True`. |
| `p6_eppm_status` | read | Working copy of each pulled project: pull time, route, pending changes (net), last push, whether the server changed since the pull (one cheap REST read). |
| `p6_eppm_push` | destructive, open world | Dry run: the REST calls, conflicts, already done items; apply after the token and `confirmation_text` `PUSH TO <server>` (the server profile name). |
| `p6_eppm_schedule` | write, open world | Schedules the project on the server, then pulls. |

Existing tools: unchanged signatures. `p6_diagnose` reports the EPPM profile, routes and their last test,
working copies. `p6_list_projects` lists the pulled projects (the server list is `p6_eppm_projects`).
`policy.TOOL_KIND` gets the new tools; the EPPM tools are Full profile only and need `allow_writes` for pull,
push and schedule. `INSTRUCTIONS` (ASCII, under 1 KB) gets one line on pull, edit, push.

## 6. Configuration, secrets, Settings

- `config.DATA_SOURCES` = ("database", "xer", "eppm"); new keys `eppm_profiles` ({name, base_url, context,
  database, user, auth: auto, oauth or login, ca_bundle, timeout_s, sql: {driver, host, port, service, user,
  schema, table_prefix} or null, confirmed, tested_at, test_digest, projects, sql_ok}) and `eppm_active`.
  A profile is confirmed by the user after a successful test of its current connection settings
  (`eppm.digest`); any change of them clears the confirmation. Config schema 4 (`_migrate_3_to_4`). Built
  in milestone 1.
- Secrets in the Credential Manager only: `eppm:<profile>` (REST password), `eppm-sql:<profile>` (SQL
  password). OAuth tokens are kept in memory for their lifetime, never written.
- Settings, Database page: a third data source "P6 EPPM server" with an `EppmPanel` (URL, database, user,
  password, auth, optional SQL connection, Test connection on the thread pool: REST login + project count,
  SQL connect + schema fingerprint + row count of PROJECT), then the project list with Pull. All strings in
  `locales/*.json` (straight quotes, no long dashes).
- HTTP: the standard library (`urllib`, as `updates.py` and `shop.py`: httpx is not installed with every
  `mcp` version), TLS verification on, optional custom CA bundle path for company certificates, timeouts,
  retries only on idempotent reads.

## 7. Code layout

- `p6mcp/eppm/__init__.py`
- `p6mcp/eppm/rest.py`: session, `get(entity, fields, filter)`, `create`, `update`, `delete`, XER export
  and download, job start and poll; error mapping to plain ValueError messages. Authentication:
  - OCI: `POST /p6ws/oauth/token` (header `authToken` = base64 of user:password, `token_exp` = lifetime),
    then `Authorization: Bearer <token>` on every call; renewed before it expires.
  - On premises: `POST /p6ws/restapi/login?DatabaseName=<name>` (the database is chosen by name), then the
    session cookie, or credentials on every call (the reference contradicts itself on cookies: spike);
    `POST /logout` at the end. OAuth on premises only when the administrator enabled it.
- `p6mcp/eppm/sql.py`: driver selection, read-only connection, `project_rows(table, proj_id)`.
- `p6mcp/eppm/mapping.py`: REST field <-> P6 column tables, enum maps, unit conversions, calendar rebuild.
- `p6mcp/eppm/store.py`: working copy build (shares the table creation and SCHEDOPTIONS handling of
  `xerstore.py`; the common part moves to a small helper module), `pull.json`.
- `p6mcp/eppm/push.py`: pending changes from the edit log, net change, conflict check, ordered apply, journal.
- `p6mcp/server.py`: `_refresh` points `DB_PATH` at the active working copy (as for XER mode), the write gate
  accepts EPPM working copies, the five tools, refusals of section 4.1.
- `p6mcp/settings_app/eppm_panel.py`, `settings_logic.py` additions.

## 8. Tests

- Fake EPPM REST server in pytest (`http.server` on 127.0.0.1, `tests/test_eppm_connection.py`): its objects are generated from the synthetic
  database of `tests/fixtures/make_db.py`, so a REST pull must rebuild that database (every column the tools
  read), and pushes are checked against the fake's state.
- SQL route tested with a SQLite file standing in for the PMDB (same tables) through the same DB-API code;
  Oracle and SQL Server type conversions tested on recorded value samples.
- Oracle: `p6_cpm_validate` match rate 1.0 and identical results of the read tools between the working copy
  and the XER mode store built from an XER export of the same project (synthetic data in CI; real data only in
  the private check, never in this repository).
- EPPM contract fixtures: response-shape tests emulate the Release 25 OpenAPI scalar ObjectId response and the
  Release 26 OpenAPI array response. These are simulated responses, not evidence from live Release 25 or 26
  servers. The live EPPM integration check remains the private P6 EPPM 25.12 server described in section 13.
- Push: net change rules, conflicts (each case), stop at the first failure and resume from the journal,
  refusal of unsupported operations, confirmation text, token bound to the plan.
- Settings panel and config migration tests as for the XER panel.
- Private manual check on the real EPPM (read only first, then one push on a test project agreed with the
  EPPM administrator).

## 9. Milestones

0. **Spike**: done on the private test server (section 13), reads and writes. Left for the first real server:
   hosting and release (D1), OAuth on OCI, DACS table prefix, per-user schedule options, size and time of a
   full read of the largest project, write rights agreed with the EPPM administrator. The original checklist: hosting and release; which login works (`authToken`
   header or `username` / `password` headers, OAuth token) and whether the session cookie is needed; one
   project read by object reads, by `exportXERProject` (if the release has it) and by SQL; units of
   durations and lags and the time zone of dates (compared with the XER export of the same project, the
   oracle); the POST 201 body; DELETE with several ids; the `readJobStatus` answer and status values;
   whether `/scheduleOptions` is per user; size and time of a full read of the largest project; write rights
   on a test project agreed with the EPPM administrator. Output: a short findings note (private, no data in
   the repository) that fixes decisions D1 to D4.
1. Configuration, credentials, Settings panel, Test connection. Done (`p6mcp/eppm/rest.py`, `sql.py`,
   `settings_app/eppm_panel.py`); checked against the test server. The on-demand install of the SQL drivers
   moves to milestone 2, with the SQL pull that needs them.
   Milestone 2 done (`eppm/drivers.py`, `eppm/store.py`, the three tools in `server.py`): checked against the
   test server, DEMO-SS225 and its baseline pulled in about 1 s, `p6_cpm_validate` match rate 1.0 on the
   working copy. Two choices made while building it: one working copy per server profile
   (`%LOCALAPPDATA%\P6MCP\eppm\<profile>\working.db`, every pulled project in it, rebuilt as a whole by each
   pull) instead of one file per project, so the tools that compare projects keep working; and relationships to
   projects that were not pulled are left out with a warning (pull both projects to keep them).
   Milestone 3 done (REST pull, `store.pull_rest`, `route` auto / sql / rest on `p6_eppm_pull`): the projects
   come from one XER export (`/export/exportXERProject`, ids = ObjectIds) built by `xerstore.build`, then the
   REST schedule options. Measured on the test server: P6 EPPM 25.12 refuses to export a baseline ("Could not
   load Project with id"), but reads its objects, so each baseline is rebuilt from REST object reads
   (`p6mcp/eppm/mapping.py`: baselineProject, WBS, activity, relationship, resourceAssignment to PROJECT,
   PROJWBS, TASK, TASKPRED, TASKRSRC with P6 codes; its copied calendars take the working time of the calendar
   of the same name). On DEMO-SS225 the REST route gives the same results as the SQL route (match rate 1.0,
   baseline finish, 36 working days of variance, planned units 54.5059 %, SPI 0.8473) in under 1 s. A pull by
   object reads alone (a server without a usable XER export) is not built. Oracle Release 25 and 26 references
   document the export endpoint, but availability and behavior on other releases or configured deployments
   have not been verified.
   Milestone 4 done (local edits, `p6mcp/eppm/pending.py`): in P6 EPPM mode the edits the push supports
   (`server.EPPM_EDIT_TOOLS`: activity, relationship and assignment edits, local backup and restore) write
   the working copy through the usual two-step flow, with no schema gate and no PM.exe check; the others are
   refused (`p6_delete_activity` per D5). The working copy is named `eppm_<profile>.db` so the edit log keeps
   servers apart; NEXTKEY gives new relationships ids from `LOCAL_ID_BASE` (2,000,000,000). Pending changes =
   the log entries since the pull (`pulled_ts`, to the millisecond), not undone, not pushed, netted per object
   and field (`pending.net`: create, update, delete; a field back to its pulled value, a link created then
   deleted, a UDF set then cleared where none was pulled all drop out; assignment rollups `TASK.*` left out;
   `refs` keep the ids a creation needs). `p6_eppm_status` lists them; `p6_eppm_pull` refuses over them unless
   `discard_pending=True` (so the tool is marked destructive). Checked on the test server: an edit and a new link
   on DEMO-SS225 are pending locally while the server keeps its values.
   Milestone 5 done (`p6mcp/eppm/push.py`, tool `p6_eppm_push`, destructive, confirmation text
   `PUSH TO <server>`): `push.plan` reads every changed object live and classifies each change (sent, already
   done, conflict; unsupported tables refuse), the token is bound to the call list through `_plan_gate`; `apply`
   sends one object per call in the order of 4.3 and stops at the first failure, a journal line per call in
   `push_<stamp>.jsonl`; the edit log entries sent or already done go into `pull.json` `pushed_entries` (so they
   are no longer pending and a new push resumes), new relationships take the server's ObjectId in the working
   copy, and a `push_eppm` edit log entry records the push. Sent fields: activity name, durations, primary
   constraint, actual dates, physical %, status; relationship type and lag; assignment budgeted, actual and
   remaining units (P6 recomputes costs and rollups). UDF edits are not allowed in P6 EPPM mode yet: the UDF
   REST calls were not checked on a server. Checked on the test server: a duration change and a new link pushed,
   read back over REST, then the reverse changes pushed, leaving DEMO-SS225 as it was. After a push the
   working copy keeps the local values while P6 may derive others (a not started activity's original duration
   follows its remaining one): pull again after scheduling on the server.
   Milestone 6 done (`p6mcp/eppm/jobs.py`, tool `p6_eppm_schedule`, a write tool with the two-step flow):
   `jobs.schedule` posts `/job/schedule` (`NewDataDate` only when asked), follows `readJobStatus` until a
   recognized final status, reads the log (`readJobLog`, `log_facts`: activities, critical count, data date,
   finish, loops), then the tool pulls the projects again (same route) only after a recognized success unless
   `pull_after=False`; it is refused while local
   changes are pending (the pull would drop them), never runs after a push by itself (D6), and records a
   `schedule_eppm` edit log entry. Checked on the test server: DEMO-SS225 scheduled in 12 s, pulled again, match
   rate 1.0. Release 25 and 26 OpenAPI both declare `GET /job/readJobStatus` as an array of
   `ReadJobLogResponse` objects with a `JobLog` property. The tested 25.12 deployment returned
   `{"JobStatus":"Complete"}` instead. The implementation treats an unrecognized status as incomplete and does
   not pull the working copy after it. Found on the test server: the pull wrote the schedule options with the
   pull time, which the staleness check read as an edit after the last F9; they are now stamped with the
   project's last schedule date.
   Milestone 7 prepared on the branch: README (P6 EPPM server section, tool counts, FAQ), site source and pages,
   CHANGELOG 3.0.0 (Unreleased), version 3.0.0 in `p6mcp/__init__.py` and `server.json`, the release checklist,
   and an instruction line sent to clients in P6 EPPM mode only (`instructions.EPPM_LINE`: push and schedule where
   a tool or skill says press F9 in P6; `data_source` joined the restart keys). The core skills themselves live
   in the skill shop catalog and are unchanged. Not done: the release (tag, build, publication), which follows
   the merge to main and the user's decision.
2. SQL pull, working copy, read tools on it, `p6_eppm_projects`, `p6_eppm_status`.
3. REST pull (calendar rebuild, schedule options).
4. Local writes on the working copy, pending changes in `p6_eppm_status`.
5. Push: dry run, conflicts, apply, journal, resume.
6. Server schedule and re-pull.
7. README tool tables (`tools/gen_docs.py`), site pages, CHANGELOG, skills that mention F9 adapted for EPPM,
   release.

## 10. Decisions

Open:

- D1. Which EPPM version and hosting the first customer uses (a real server answers it).

Decided by the user on 2026-11-24, after the spike:

- D2. The pull takes the project **and its current baseline** (the BaselineProject named by
  `CurrentBaselineProjectObjectId`; none when the field is empty), so baseline variance, BEI and milestones
  vs baseline work. The XER export of a baseline ObjectId is still to try (milestone 3).
- D3. SQL Server through **`pymssql`**, Oracle through `oracledb`, both **installed on demand**: not in every
  install, only when the user configures a SQL connection (Settings installs the wheel into the product's
  environment, with the user's yes, then Test connection).
- D4. A push **stops at the first failed call**; the journal records what reached the server and a new push
  resumes with the rest. No automatic undo.
- D5. **No activity deletes in version 1**: `p6_delete_activity` is refused in EPPM mode (deletes are made in
  EPPM itself). Relationship deletes are pushed.
- D6. **No automatic schedule after a push**: the push result says the project needs scheduling;
  `schedule=True` on the push or `p6_eppm_schedule` runs it when the user asks.
- D7. The EPPM backend ships as **3.0.0**.
- D5 is superseded since 2026-12-23: creating, moving and deleting activities and adding, deleting and
  swapping assignments are pushed too; section 14 lists what was verified on the live server.

## 11. Risks

- REST field coverage differs by EPPM version: fields missing on the customer's version make the REST route
  less exact than SQL; the spike lists them and the pull warns.
- Reviewing an OpenAPI document establishes the documented contract, not that a server implements that
  contract identically. For Releases 25 and 26, the documented create response shapes differ, the XER export
  documents 201 while the tested 25.12 deployment returned 200, and the documented `readJobStatus` response
  schema does not describe the status returned by that deployment. The client has compatibility handling for
  the observed and documented cases, but Release 26 has not had a live integration test.
- Calendars are not readable as working time through the 25.12 REST objects: the REST route needs the XER
  export (or SQL), and a server without either cannot feed the engine.
- No transaction across REST calls: mitigated by the dry run checks, ordered apply and the journal.
- No paging in plain REST reads: a very large project can time out; mitigated by the XER export route,
  per-WBS reads and small field lists.
- Schedule options may be stored per user on EPPM (the REST key includes UserObjectId): the working copy must
  take the options the server scheduler will use, to be confirmed in the spike.
- OCI session lifetimes: token refresh in `rest.py`.
- Company proxies and TLS inspection: custom CA bundle and proxy settings (3.4.0: Windows or environment proxy by
  default, or one per server profile; Basic proxy sign-in only, a PAC script is not run).

## 12. Sources

- P6 EPPM REST API, Release 25: [endpoints](https://docs.oracle.com/cd/G18294_01/English/Integration_Documentation/rest_api/rest-endpoints.html),
  [OAuth](https://docs.oracle.com/cd/G18294_01/English/Integration_Documentation/rest_api/D99930.html),
  [login](https://docs.oracle.com/cd/G18294_01/English/Integration_Documentation/rest_api/op-login-post.html),
  [filters](https://docs.oracle.com/cd/G18294_01/English/Integration_Documentation/rest_api/D99716.html),
  [large reads](https://docs.oracle.com/cd/G18294_01/English/Integration_Documentation/rest_api/D102457.html),
  [activity](https://docs.oracle.com/cd/G18294_01/English/Integration_Documentation/rest_api/op-activity-get.html),
  [schedule job](https://docs.oracle.com/cd/G18294_01/English/Integration_Documentation/rest_api/op-job-schedule-post.html),
  [XER export](https://docs.oracle.com/cd/G18294_01/English/Integration_Documentation/rest_api/op-export-exportxerproject-post.html),
  [schedule options](https://docs.oracle.com/cd/G18294_01/English/Integration_Documentation/rest_api/op-scheduleoptions-get.html),
  [OpenAPI specification](https://docs.oracle.com/cd/G18294_01/English/Integration_Documentation/rest_api/openapi.json).
- [DACS, read-only SQL on OCI](https://docs.oracle.com/cd/F25602_01/English/dacs/141414.htm);
  [Primavera Data Service](https://docs.oracle.com/en/industries/construction-engineering/primavera-administration/25/data-service/D141674.html).
- Release 26 REST reference and local snapshot under `P6资料库/Oracle/P6-EPPM-26/` (writes, jobs, baselines):
  [REST API documentation](https://docs.oracle.com/en/industries/construction-engineering/primavera-p6-project/26/rest-api/),
  [OpenAPI specification](https://docs.oracle.com/en/industries/construction-engineering/primavera-p6-project/26/rest-api/openapi.json),
  [PUT activity](https://docs.oracle.com/en/industries/construction-engineering/primavera-p6-project/26/rest-api/op-activity-put.html),
  [POST relationship](https://docs.oracle.com/en/industries/construction-engineering/primavera-p6-project/26/rest-api/op-relationship-post.html),
  [readJobStatus](https://docs.oracle.com/en/industries/construction-engineering/primavera-p6-project/26/rest-api/op-job-readjobstatus-get.html),
  [assignProjectAsBaseline](https://docs.oracle.com/en/industries/construction-engineering/primavera-p6-project/26/rest-api/op-project-assignprojectasbaseline-post.html).

## 13. Spike results (milestone 0, test server, 2026-11-24)

Server: P6 EPPM 25.12 (build 80561) on Windows Server 2022, SQL Server 2022 Developer (case-insensitive
collation), WebLogic 14.1.2 with JDK 17, in a private Hyper-V VM. Data: the synthetic DEMO-SS225 and
DEMO-SS225_BL XERs (214 activities, 332 relationships, 251 assignments), imported through P6 web. Tool: the
private spike script (`spike.py`, `--write` limited to the test project). Every write was restored and
checked.

| Topic | Result |
|---|---|
| Login | `POST /restapi/login?DatabaseName=PMDB` with the `authToken` header (base64 user:password): 200 and a `JSESSIONID` cookie, which carries the session; without it, or with Basic alone, 401. `POST /logout` at the end. OAuth not tried (on premises). |
| Database name | `PMDB`, the name in P6's login list. On this server it equals the SQL database name, so which of the two REST expects when they differ is not measured. |
| Object reads | 214 activities in 0.12 s (200 KB), 332 relationships 0.07 s, 251 assignments 0.05 s. Counts equal the XER. |
| Units and dates | Hours for durations and lags; activity dates without offset, equal to the stored wall clock; update and schedule stamps with the server offset; numbers as JSON strings. |
| Enums | Text: "Task Dependent", "Start Milestone", "Finish Milestone", "Not Started", "In Progress", "Completed", "Finish to Start", "Fixed Duration and Units", "Physical". |
| Calendars | REST `calendar` lists 18 fields, without work week or exceptions; working time only from the XER export or SQL. |
| XER export | Works, in the POST answer; no SCHEDOPTIONS table. |
| SQL | `pymssql` with a `db_datareader` login: TASK = standalone columns + 19; TASK and TASKPRED counts equal REST; PREFER, NEXTKEY, CALENDAR, REFRDEL readable; PROJPROP empty, no SCHEDOPTIONS. |
| Schedule options | Only through `GET /scheduleOptions` (32 fields, one row for the project). |
| Changed since | `LastUpdateDate:gt:'YYYY-MM-DD[ T]HH:MM:SS'` works; with an offset, 400. |
| Writes | PUT activity, POST and DELETE relationship as in 4.3; no optimistic lock (stale stamp accepted). |
| Schedule job | As in 4.4: Pending, then Complete after 5 s; scheduling log readable; P6 dates = this server's engine dates (0 differences on 214 activities, early and late dates, total and free float). |
| Baseline | `POST /project/assignProjectAsBaseline?OriginalProjectObjectId=<baseline project>&TargetProjectObjectId=<project>` turns the first project into a baseline of the second (it leaves the project list); `CurrentBaselineProjectObjectId` stays empty until `PUT /project` sets it. P6 web's Define Baselines Add created a copy even though the dialog was cancelled. |

## 14. Create, move and delete in a push (live test server, 2026-12-23)

Server: the P6 EPPM 25.12 test deployment at `http://192.168.14.18:8206` (context `p6ws`, database
`P6EPPM`), project `P6MCP-T01` (ObjectId 369, WBS `P6MCP-T01.ROOT.T1` 3684 / `T2` 3685, activities
A1000-A1030 35845-35848, resource `R-ENG` 1316, role `ROLE-ENG` 332). Driven through the product's own tools
(`p6_add_activities`, `p6_add_relationships`, `p6_add_assignments`, `p6_update_activities`,
`p6_move_activities`, `p6_update_assignments`, `p6_delete_assignments`, `p6_delete_activity`,
`p6_eppm_discard`, `p6_eppm_push`, `p6_eppm_schedule`) over the REST route; every result was read back from
the server with REST reads.

| Scenario | Result |
|---|---|
| Create | Two activities (L1000 in T1, 5 d; L1010 in T2, 3 d), two relationships (A1030 -> L1000 FS, L1000 -> L1010 SS +1 d) and one assignment (L1000 R-ENG / ROLE-ENG). The push dry run listed 5 POSTs; the apply returned `new_ids` `TASK:2000000000` 35850, `TASK:2000000001` 35851, `TASKPRED:2000000000` 1234, `TASKPRED:2000000001` 1235, `TASKRSRC:2000000000` 6642. Read back: activities 35850 / 35851 with `WBSObjectId` 3684 / 3685, `CalendarObjectId` 597, planned and remaining duration 40 / 24; relationships 1234 (35848 -> 35850, Finish to Start, lag 0.0) and 1235 (35850 -> 35851, Start to Start, lag 8.0); assignment 6642 resource 1316, role 332, `PlannedUnits` 320.0, `RemainingUnits` 320.0, `PlannedUnitsPerTime` 8.0. |
| Server schedule | `p6_eppm_schedule` on the project: job Complete, log 6 activities / 5 relationships, pull afterwards TASK 6, TASKPRED 5, TASKRSRC 3. Recalculated dates: A1000 12-01 08:00 -> 12-07 17:00, A1010 12-08 -> 12-10, A1020 12-11 -> 12-11, A1030 (milestone) 12-11 17:00, L1000 12-14 08:00 -> 12-18 17:00 (FS after A1030, through the weekend), L1010 12-15 08:00 -> 12-17 17:00 (SS +1 d after L1000, total float 1 d). |
| Update and move | L1010 renamed and `original_days` 3 -> 4, moved T2 -> T1 (`p6_move_activities`), L1000 assignment units 320 -> 360. The push dry run showed one PUT for the activity (`Name`, `PlannedDuration` 32.0, `RemainingDuration` 32.0, `WBSObjectId` 3684) and one PUT for the assignment (`PlannedUnits` 360.0, `RemainingUnits` 360.0, `PlannedUnitsPerTime` 9.0, `RemainingUnitsPerTime` 9.0); the read back equalled both. |
| Swap resource and role | A second resource/role (R-DES 1317, ROLE-DES 333) was assigned to A1020 on the server first so that the pull carried it (see the note below). `p6_update_assignments` on A1000 with `new_resource` R-DES / `new_role` ROLE-DES then `new_resource` R-ENG / `new_role` ROLE-ENG. Each was one PUT of `TASKRSRC` 6639; read back after the first: resource 1317, role 333, `PlannedUnits` 320.0, `PlannedUnitsPerTime` 8.0; after the second the resource/role ids returned to 1316 / 332. |
| Delete assignment | L1000 R-ENG (6642) and the temporary A1020 R-DES (6643): one DELETE each, both absent from later REST reads. |
| Delete activity | L1000 (35850) with its two relationships: `p6_delete_activity` removed the relationships locally and the pending list had only the `TASK` delete. After the push the REST reads showed the activity gone and its two relationships (1234, 1235) removed by the server itself (cascade); the project kept A1000-A1030 and L1010 with relationships 1231-1233. |
| Discard | A created activity (L1020) discarded: row removed, pending 0. A deleted activity (L1010) discarded: row restored with its edited fields (new name, 4 days, WBS T1). A created relationship and a created assignment discarded together: both removed. The server was never called in these three cases. |

Notes:

- The pull brings only the resources and roles the project actually uses (RSRC 1 before R-DES was assigned on
  the server, 2 afterwards). A swap can therefore only target a resource or role that is already in the
  working copy; a resource never used on the project is not known locally.
- `p6_eppm_status` `rows` is the per-table count of the last pull, not a live count of the working copy: after
  local edits and discards it still showed the pull's numbers until the next pull.
- Leftover test data on the server: L1010 remains in `P6MCP-T01` as "联调-安装施工(已改名)", 4 days, in WBS T1,
  with no predecessor (early 12-01, finish 12-04, total float 5 d after the final schedule). The temporary
  A1020 assignment and the L1000 activity, its relationships and its assignment were removed.
- Only this one 25.12 deployment was used; Release 26 and OCI/OAuth were not tested live.

## 15. WBS nodes: create, edit, move and delete (live test server, 2026-12-23)

Server: the same P6 EPPM 25.12 test deployment at `http://192.168.14.18:8206` (context `p6ws`, database
`P6EPPM`), project `P6MCP-T01` (ObjectId 369). Before the test the project held three WBS rows returned by
`GET /wbs?Filter=ProjectObjectId :eq: 369` — `ROOT` "Root WBS" (ObjectId 3683, parent 3681, SequenceNumber 10)
and its children `T1` 设计阶段 (3684, seq 10) and `T2` 采购阶段 (3685, seq 20) — and six activities (A1000-A1030
35845-35848, L1010 35851, A1040 35855, relationships 1231-1233). The pull also brings the project node row
`P6MCP-T01` (3681, parent 3667, `proj_node_flag` Y) from the XER export; it is the root of the working copy's
WBS tree. Driven through `p6_eppm_pull` and the product's tools (`p6_create_wbs`, `p6_add_activities`,
`p6_update_wbs`, `p6_delete_activity`, `p6_delete_wbs`, `p6_eppm_push`) over the REST route; every result was
read back from the server with REST reads and compared with `p6_list_wbs`.

| Scenario | Result |
|---|---|
| Create nodes and activities under them | `p6_create_wbs`: `T3` 施工阶段 under `ROOT` (sequence 30, after T2's 20), `T3A` 土建施工 and `T3B` 安装施工 under `ROOT.T3` (10, 20), `T4` 调试阶段 under `ROOT` (40) — working-copy ids 2000000000-2000000003. `p6_add_activities`: C3000 土方开挖 5 d in T3A, C3010 基础施工 6 d in T3A (FS after C3000), C3020 设备安装 4 d in T3B (FS after C3010), C4000 联动试车 3 d in T4 (FS after C3020). The push dry run listed 11 calls: POST /wbs T3 (ParentObjectId 3683, SequenceNumber 30), T3A (ParentObjectId 2000000000, the local id of T3), T3B, T4 (ParentObjectId 3683, 40), then POST /activity C3000 (WBSObjectId 2000000001), C3010, C3020 (2000000002), C4000 (2000000003), then POST /relationship C3000 -> C3010, C3010 -> C3020, C3020 -> C4000. The apply returned `new_ids` PROJWBS 2000000000 -> 3694, 2000000001 -> 3695, 2000000002 -> 3696, 2000000003 -> 3697; TASK 2000000000 -> 35852, 2000000001 -> 35853, 2000000002 -> 35854, 2000000003 -> 35865; TASKPRED 2000000000 -> 1236, 2000000001 -> 1237, 2000000002 -> 1238. Read back: T3 3694 (parent 3683, seq 30), T3A 3695 (parent 3694, seq 10), T3B 3696 (parent 3694, seq 20), T4 3697 (parent 3683, seq 40); activities 35852 / 35853 in 3695, 35854 in 3696, 35865 in 3697 with PlannedDuration 40 / 48 / 32 / 24 h; relationships 1236 (35852 -> 35853), 1237 (35853 -> 35854), 1238 (35854 -> 35865), Finish to Start, lag 0.0. The working copy was remapped to the server ids (no local id left); `p6_list_wbs` rollups: T3 3 activities, T3A 2, T3B 1, T4 1, ROOT 10; pending 0. |
| Edit, recode, reorder, move | `p6_update_wbs`: T3B -> code `T3I`, name 安装工程; T4 -> parent `ROOT.T3`, sequence 30; T2 -> sequence 5. The push dry run showed PUT /wbs {ObjectId 3696, Code 'T3I', Name '安装工程'}, PUT /wbs {ObjectId 3697, ParentObjectId 3694, SequenceNumber 30}, PUT /wbs {ObjectId 3685, SequenceNumber 5}; the apply sent the three and answered `applied`. Read back: T2 seq 5, T3I 3696 (parent 3694, seq 20), T4 3697 (parent 3694, seq 30), T1 3684 (seq 10); the local list matched; pending 0. |
| Delete activities, then nodes | `p6_delete_activity` for C4000, C3020, C3010, C3000 (each dry run gave "DELETE ACTIVITY P6MCP-T01 <Activity ID>"); their relationships went locally with them and the pending list held only the four TASK deletes. `p6_delete_wbs` on T3 was refused ("WBS P6MCP-T01.ROOT.T3 has child nodes (...): delete or move them first."). The push sent 4 DELETE /activity (C4000, C3020, C3010, C3000): applied; relationships 1236-1238 are gone from the server (cascade). Then `p6_delete_wbs` T3A ("DELETE WBS P6MCP-T01 ROOT.T3.T3A"), T3I, T4 and T3, each a dry run and an apply: applied. |
| Delete a branch in one push | The first push dry run of the five pending changes (T2 seq 20, delete T3A, T3I, T4, T3) was refused: conflict "WBS T3 '施工阶段': the WBS holds 3 child node(s) and 0 activities on the server now: P6 EPPM would delete them with it" — the guard counted children that the same push was deleting. Fixed in `eppm.push.plan`: children and activities that this push removes first (activity and WBS moves and deletes are sent before any WBS delete) are not counted, and WBS deletes are ordered descendants first whatever the order of the pending list. The same pending list then pushed 5 calls: PUT /wbs T2 SequenceNumber 20, DELETE /wbs T3A 3695, T3I 3696, T4 3697, T3 3694 (children before their parent); applied, pending 0. The guard still refuses a node while the server holds a child or activity this push does not remove (unit test, section 8). |
| Top-level node, default parent | `p6_create_wbs` T9 顶层测试节点 with no `parent`: placed under the project node (`P6MCP-T01.T9`, sequence 20 after ROOT's 10). The push sent POST /wbs {Code 'T9', Name '顶层测试节点', ParentObjectId 3681, SequenceNumber 20, ProjectObjectId 369}; the server accepted it and answered 3698; read back: 3698 T9, parent 3681, seq 20, next to ROOT. Deleted again: DELETE /wbs?ObjectId=3698, applied. |

Notes:

- `GET /wbs` with `ProjectObjectId :eq: 369` does not return the project node row (3681); the XER export of
  the pull does. A node created without `parent` is therefore sent with `ParentObjectId` 3681 and becomes a
  top-level WBS node beside ROOT: accepted by the server (measured above). `ParentObjectId` must be a PROJWBS
  ObjectId; the project's own ObjectId (369) answered 400 "The Project was deleted by another user" in the
  earlier probe.
- Not exercised live: a node deleted in the same push as its activities or as a child moved out, and a node
  changed on the server after the pull (conflict). Unit tests cover them (section 8). No WBS summary
  activity was in the project, so no F9 was involved; the test did not schedule the project.
- Leftover test data on the server: none. Final REST read: WBS 3683 ROOT (parent 3681, seq 10), 3684 T1
  (seq 10), 3685 T2 (seq 20); activities 35845-35848, 35851, 35855; relationships 1231-1233 — as before the
  test. The test deployment is a private 25.12 instance; Release 26 and OCI/OAuth were not tested live.


## 16. Activity details: steps, notebook notes and expenses (live test server, 2026-12-23)

Server: the same P6 EPPM 25.12 test deployment at `http://192.168.14.18:8206` (context `p6ws`, database
`P6EPPM`), project `P6MCP-T01` (ObjectId 369), activity A1040 (ObjectId 35855). Before the test the project
had no step, notebook note or expense. Driven through the product's own tools (`p6_eppm_pull`,
`p6_update_steps`, `p6_update_notebooks`, `p6_update_expenses`, `p6_eppm_status`, `p6_eppm_push`,
`p6_eppm_discard`) over the REST route; every result was read back from the server with REST reads
(`GET /activityStep`, `/activityNote`, `/activityExpense`).

What the server does (measured with direct REST calls first):

| Entity | Measured |
|---|---|
| `activityStep` | `POST` with `ActivityObjectId`, `Name`, `Description`, `SequenceNumber`, `Weight`, `PercentComplete`, `IsCompleted` answers `["ObjectId"]`. `PercentComplete` is a fraction **0..1**: 0.5 was read back 0.5, 50 was refused ("may not be set to greater than 1"); the working copy keeps `complete_pct` 0..100. `IsCompleted` is a JSON boolean. `Description` keeps the HTML it is sent. `PUT` {ObjectId, changed fields} answers `true` and leaves the other fields. `DELETE /activityStep?ObjectId=` answers `true`. The XER export returns the step as `TASKPROC` (`complete_pct` 50.0, `complete_flag` Y/N, `proc_descr` the HTML). |
| `activityNote` | `POST` {ActivityObjectId, NotebookTopicObjectId, Note} answers `["ObjectId"]`; `Note` keeps the HTML, `RawTextNote` is its plain text. `PUT` {ObjectId, Note} replaces the text; `DELETE /activityNote?ObjectId=` removes it. `GET /notebookTopic` lists every topic (30 on the server: "Vendor Issues" 1, "Review Comments" 19, "Current Status" 23 ...); the XER export of a project carries only the topics its notes use, so a pull now also reads `/notebookTopic` and `/expenseCategory` into MEMOTYPE and COSTTYPE. |
| `activityExpense` | `POST` {ActivityObjectId, ExpenseItem, ExpenseCategoryObjectId, PlannedCost, RemainingCost, PlannedUnits, PricePerUnit, UnitOfMeasure, AccrualType, AutoComputeActuals, Vendor, DocumentNumber, ExpenseDescription} answers `["ObjectId"]`; `AccrualType` is the English text (`Start of Activity` / `End of Activity` / `Uniform Over Activity` = `CL_Start` / `CL_End` / `CL_Uniform` in `PROJCOST.cost_load_type`), `AutoComputeActuals` a JSON boolean, the description keeps its HTML. `PUT` {ObjectId, changed fields} recalculates `AtCompletionCost` / `AtCompletionUnits` itself (1500.0 / 3.0 after planned cost 1500, units 3). `DELETE /activityExpense?ObjectId=` answers `true`. `GET /expenseCategory` lists the 11 categories (`Materials` 4 ... `Consulting` 26, `Travel` 27 ...). |

| Scenario | Result |
|---|---|
| Create | One working copy, pulled after the probe rows were removed: `MEMOTYPE` 30 rows and `COSTTYPE` 11 rows came from the server catalogues, `TASKPROC` / `TASKMEMO` / `PROJCOST` exist empty, NEXTKEY seeds `proc_id`, `memo_id`, `cost_item_id` at 2000000000. `p6_update_steps` A1040 "设计交底" add (weight 2, 25 %, description "Kickoff with vendor & QA"), `p6_update_notebooks` A1040 topic "Current Status" text "第一次状态更新 / 等待图纸会审", `p6_update_expenses` A1040 "施工图审查费" add (category Consulting, 1 x 1000, vendor 审图中心, PO-2026-01, uniform, "第三方审查"). `p6_eppm_status`: 3 pending (`TASKPROC`/`TASKMEMO`/`PROJCOST` create). The push dry run listed 3 POSTs with `risk` low 3, `reschedule_needed` false; the apply sent POST /activityStep (PercentComplete 0.25, IsCompleted false), POST /activityNote (NotebookTopicObjectId 23), POST /activityExpense (PlannedCost 1000.0, RemainingCost 1000.0, PlannedUnits 1.0, PricePerUnit 1000.0, AccrualType "Uniform Over Activity") and returned `new_ids` TASKPROC 2000000000 -> 5745, TASKMEMO 2000000000 -> 9552, PROJCOST 2000000000 -> 755. Read back from the server: step 5745 (Name 设计交底, Weight 2.0, PercentComplete 0.25, IsCompleted false, Description the MSHTML document), note 9552 (RawTextNote "第一次状态更新\n等待图纸会审", topic 23), expense 755 (ExpenseItem 施工图审查费, category 26, PlannedCost 1000.0, Vendor 审图中心, AccrualType "Uniform Over Activity"). The working copy rows took the server ids, NEXTKEY moved to 2000000001; pending 0. |
| Update | After a new pull: `p6_update_steps` "设计交底" -> "设计交底会", weight 3, 50 %; `p6_update_notebooks` "Current Status" -> "第二次状态更新"; `p6_update_expenses` budgeted_cost 1500, vendor 审图中心2. `p6_eppm_status` showed 3 updates: step `proc_name, proc_wt, complete_pct`; notebook `task_memo`; expense `cost_per_qty, target_cost, remain_cost, vendor_name`. The first push dry run was refused with a conflict on the notebook: the XER export of the server drops the CR LF of a text, so the pulled value ("...EN">\r\n<HTML>...") differed from the server's `Note`. Fixed: the edit log keeps step descriptions, notebook text and expense descriptions without CR LF (details._snap), and the push compares and sends them in that form (push._doc). The push then listed PUT /activityStep (Name, Weight, PercentComplete 0.5), PUT /activityNote, PUT /activityExpense (PricePerUnit 1500.0, PlannedCost 1500.0, RemainingCost 1500.0, Vendor 审图中心2) — changed fields only — applied; read back from the server: 设计交底会 3.0 0.5, RawTextNote 第二次状态更新, expense 1500.0 / 1500.0 / 1500.0 / 审图中心2. The next pull showed the same values; pending 0. |
| Delete | After that pull: `p6_update_steps` / `p6_update_notebooks` / `p6_update_expenses` delete the three rows. `p6_eppm_status`: 3 deletes. Push dry run: 3 DELETEs, risk low 3. Apply: DELETE /activityStep?ObjectId=5745, /activityNote?ObjectId=9552, /activityExpense?ObjectId=755; the server reads are empty; pending 0. |
| Discard | (a) Three created rows (step, notebook topic "Review Comments", expense category Travel) discarded: rows removed from the working copy, pending 0, the server was not called. (b) After a create push and pull: step weight/pct/description, notebook text and expense budget/vendor updated, then discarded: each reported "back to its pulled values", the working copy rows hold the pulled values again (weight 1.0, 0 %, the pulled HTML, budget 100.0, no vendor), pending 0. (c) The same three rows deleted locally and discarded: "deleted locally, put back", rows restored with their server ids 5746 / 9553 / 756, pending 0. (d) The restored rows then deleted and pushed: 3 DELETEs, pending 0. |

Notes:

- Rules of the mapping (`p6mcp.eppm.push`): TASKPROC -> activityStep (`proc_name` Name, `proc_descr` Description,
  `seq_num` SequenceNumber, `proc_wt` Weight, `complete_pct` PercentComplete x0.01, `complete_flag`
  IsCompleted), TASKMEMO -> activityNote (`task_memo` Note, `memo_type_id` NotebookTopicObjectId),
  PROJCOST -> activityExpense (`cost_name` ExpenseItem, `cost_type_id` ExpenseCategoryObjectId, `target_qty`
  PlannedUnits, `qty_name` UnitOfMeasure, `cost_per_qty` PricePerUnit, `target_cost` PlannedCost, `act_cost`
  ActualCost, `remain_cost` RemainingCost, `cost_load_type` AccrualType, `auto_compute_act_flag`
  AutoComputeActuals, `vendor_name` Vendor, `po_number` DocumentNumber, `cost_descr` ExpenseDescription).
  Detail calls go right after the activity creations of the same push (a step, note or expense of a locally
  added activity names the server's ActivityObjectId) and before activity deletes. A detail change whose
  activity is deleted in the copy is not sent (the server removes it with the activity).
- The expense's `acct_id` (cost account), `pobs_id`, `cbs_id` and `contract_manager_import` are not sent: the
  REST export does not carry the ACCOUNT table into the working copy, so `cost_account` cannot be set on a
  pulled copy and `acct_id` is NULL there. Expenses are limited to the columns listed above.
- Risk summary of a push dry run: `risk.low` counts activity detail calls (steps, notebook notes, expenses:
  P6 does not reschedule from them), `risk.medium` schedule data (WBS nodes, activities, relationships,
  assignments: dates are recalculated by the next schedule), `risk.high` a deleted activity or WBS node;
  `reschedule_needed` is true when any call is medium or high. In the delete scenario above: 3 low + 1
  medium (the renamed activity), `reschedule_needed` true.
- Not exercised live: a detail row of an activity created in the same push (unit test), two notebook topics
  on one activity, a step of a project whose option "Activity percent complete based on activity steps" is
  on (the local `_steps_physical` then also edits `TASK.phys_complete_pct`, which the push already sends),
  and activity codes / UDFs (the test server has no `activityCodeType` / `udfType` data).
- Leftover test data on the server: none. Final REST read: `activityStep`, `activityNote`, `activityExpense`
  of A1040 empty; activities 35845-35848, 35851, 35855; WBS 3683 ROOT, 3684 T1, 3685 T2; relationships
  1231-1233. The test deployment is a private 25.12 instance; Release 26 and OCI/OAuth were not tested live.


## 17. Write safety of a server profile: scope, deletions, limits, snapshot (2026-12-23)

What a push may do to a server is set per server profile (`eppm_profiles[i]` in `config.json`), checked by
`p6mcp/eppm/safety.py`. All four keys are optional; a profile saved before them (no key) gets the default, so
every existing profile behaves as "plan edits, no deletions, 200 calls at most, every pulled project".

| key | default | what it does |
|---|---|---|
| `write_scope` | `plan` | `plan`: the pushes of 4.7.0 and before (WBS nodes, activities, relationships, resource assignments, steps / notebook notes / expenses) and the server schedule. `extended`: also UDFs, activity codes, schedule options, calendars, baselines and the out-of-sequence fix. `admin`: also enterprise resources, EPS nodes, deleting a project and an XER import that replaces project data. |
| `allow_delete` | `false` | `false`: a push that deletes an activity or a WBS node (the `high` risk of its risk summary) is refused. |
| `max_changes_per_push` | `200` | the most REST calls one push may send (1..10000). |
| `allowed_projects` | `[]` | Project IDs a push may touch, compared without case; empty = every project pulled into the working copy. |

Where it is checked:

- **At the edit tool** (`registry._before_call`, after the EPPM edit-tool check): a tool in `safety.TOOL_SCOPE`
  is refused on the working copy of a server whose `write_scope` is below what the tool needs, with the scope
  it needs and the one the server has. The working copy is not changed. (Until that tool is added to
  `EPPM_EDIT_TOOLS` the older refusal "not available on a P6 EPPM working copy" comes first.)
- **At the push** (`p6_eppm_push`, inside the plan the dry run and the apply both build): every planned call
  needs the scope of its table (`safety.TABLE_SCOPE`) and of the tools that made the change (each pending change
  now names them, `pending.net` -> `changes[].tools`; `p6_fix_out_of_sequence` writes TASKPRED rows but needs
  `extended`, for example). The reasons are added to the dry run's `refuse_reasons` (with `would_refuse`), and
  the apply refuses with the same text, so a scope lowered after the edits still holds. Deleting calls
  (`risk == "high"`) need `allow_delete`; more calls than `max_changes_per_push` are refused; a change of a
  project not in `allowed_projects` is refused.
- **Confirmation text**: a push that would delete objects asks for `PUSH TO <server> AND DELETE <n>` (n = the
  deleting calls of the plan; ` AND SCHEDULE` follows when `schedule=True`). The suffix is kept with the
  confirmation token (`confirm.TokenStore.issue(extra=...)`), so the apply checks the same text the dry run
  showed; a push without deletions keeps `PUSH TO <server>`.
- **Dry run report**: `write_safety` in the dry run result = `{write_scope, needed_scope, allow_delete,
  max_changes_per_push, allowed_projects, deletes}`: what the server allows and what the planned calls need.
- **Snapshot before the push**: right before the calls are sent, `store.snapshot(profile)` copies the working
  copy to `<store>/snapshots/eppm_<stamp>.db` (the newest `backup_retention` copies kept, default 10); the
  result and the manifest `pushes[-1]` carry its path as `snapshot`. A snapshot that cannot be written stops the
  push before any call is sent (`applied: false`, nothing pending is lost).
- **Remote clients**: `policy.REMOTE_NEVER` now also holds `p6_eppm_schedule` (a server schedule rewrites the
  dates of every activity on the server). `p6_eppm_push`, the deletes and the restores were already never
  remote.
- **Settings**: the four keys are accepted by `settings_logic.update_eppm_profile` (they are not connection
  settings: the tested connection stays confirmed) and validated by `config._check_eppm`
  (`_check_eppm_safety`).

What is NOT covered: the PrimaPilot Settings window has no controls for the four keys yet (the EPPM panel is
being reworked separately); they are set in `config.json` or through `update_eppm_profile`. `extended` and
`admin` have no push tables yet: the tools that need them stay refused as "not available on a P6 EPPM working
copy" until their REST calls are implemented and verified.

Tests (`tests/test_eppm_push.py`): default refuses a delete and the refusal keeps the token away; `allow_delete`
turns it into `PUSH TO srv AND DELETE 1` and a wrong text is refused; a push without deletes keeps `PUSH TO
srv`; `max_changes_per_push`; `allowed_projects` (case ignored); `safety` unit cases (scopes, `need_of`,
`confirm_suffix`, `edit_refusal`); config and `settings_logic` validation; snapshot before the push, a failed
snapshot sends nothing, retention keeps the newest `backup_retention`. `tests/test_remote.py`:
`p6_eppm_schedule` is never listed remotely.

Live check on the 25.12 test server (2026-12-23, 192.168.14.18:8206, project P6MCP-T01), through the product's
own tools: a new activity `ZSAFE1` pushed under the default profile (dry run `risk` medium 1, `write_safety`
plan / allow_delete false / deletes 0, text `PUSH TO srv`; snapshot written, pending 0); a pull; the activity
deleted locally -> dry run `would_refuse`, `risk.high` 1, `deletes` 1, no token; `allow_delete=true` -> dry run
text `PUSH TO srv AND DELETE 1`; a first apply with `PUSH TO srv` was refused ("pass confirmation_text="PUSH TO
srv AND DELETE 1" exactly"); the apply with that text sent one DELETE, wrote a new snapshot, manifest `pushes[-1]`
has `snapshot`, pending 0; REST readback: the project has its six activities again (A1000, A1010, A1020, A1030,
A1040, L1010), no ZSAFE1. `max_changes_per_push`, `allowed_projects`, an `extended` scope tool and a failed
snapshot were verified by the unit tests and the fake server only. No leftover test data.

## 18. Activity UDF values and activity codes in a push (live test server, 2026-12-23)

`p6_update_udfs` and `p6_update_activity_codes` now also work on the working copy of an EPPM server: the edit is
made locally as on any database and `p6_eppm_push` sends it (create, replace, clear) with the same conflict check,
two-step confirmation, first-failure stop and snapshot as the other tables. Both need the `extended` write scope
(`safety.TOOL_SCOPE` and `safety.TABLE_SCOPE` already list `UDFVALUE` / `TASKACTV`), so a profile left at the
default `plan` refuses the edit at the tool and a push planned before the scope was lowered is refused again.
They are no longer in `registry._eppm_refusal`.

REST behaviour, measured on the 25.12 test server and checked against the Release 25 OpenAPI:

| local | REST entity | key | create | update | delete |
|---|---|---|---|---|---|
| TASKACTV (one code per type per activity) | `activityCodeAssignment` | `ActivityObjectId`, `ActivityCodeTypeObjectId` | `POST {ActivityObjectId, ActivityCodeObjectId}` | `PUT {ActivityObjectId, ActivityCodeObjectId, ActivityCodeTypeObjectId}` (replace) | `DELETE` body `[{ActivityObjectId, ActivityCodeTypeObjectId}]` |
| UDFVALUE of an activity | `udfValue` | `UDFTypeObjectId`, `ForeignObjectId` (= activity ObjectId) | `POST {UDFTypeObjectId, ForeignObjectId, ProjectObjectId, <field>}` | `PUT {UDFTypeObjectId, ForeignObjectId, <field>}` | `DELETE` body `[{UDFTypeObjectId, ForeignObjectId}]` |

- Neither entity has an `ObjectId`: a POST answers with the created object as a one-element array (the push
  only checks that the answer is not empty; `KEYED` in `push.py`), a DELETE carries the two ids in the JSON body.
  The conflict check reads them back with `GET /udfValue?Filter=ForeignObjectId :eq: <activity>` and
  `GET /activityCodeAssignment?Filter=ActivityObjectId :eq: <activity>` (`_live_keyed`), one call per activity
  named in the pending changes.
- **UDF data type -> REST field** (`UDF_VALUE`): `FT_TEXT -> Text`, `FT_STATICTYPE -> Indicator`,
  `FT_START_DATE -> StartDate`, `FT_END_DATE -> FinishDate`, `FT_INT -> Integer`, `FT_FLOAT_2_DECIMALS -> Double`,
  `FT_MONEY -> Cost`. `FT_CODE` (a UDF that holds an activity code) is refused by the plan: REST has a
  `CodeValue` field, but writing it was not attempted on the test server. A UDF type that is not in the working
  copy's `UDFTYPE` table (or is a non-activity UDF) is a conflict, not a guess.
- **Indicator**: the working copy keeps `UDF_G1..UDF_G4`, REST the colour; measured on the test server
  `Red -> UDF_G1`, `Yellow -> UDF_G2`, `Green -> UDF_G3`, `Blue -> UDF_G4` (and read back the same way). `UDF_G0`
  has no REST value and is refused by the plan; no icon is `NULL` after a pull.
- **Action is always `update`**: `_udf_set` / `_code_set` log `update_udf` / `update_activity_code` even when the
  server has no value yet (`pulled` is `None`). The plan therefore reads `pulled is None` + no row on the server
  as "create" (POST), a row whose value equals `pulled` as "update" (PUT, or DELETE for a clear), a row already
  equal to the local value as `already_done`, and anything else as a conflict that refuses the whole push.
- **Order**: `UDFVALUE` and `TASKACTV` follow `PROJCOST` (before the relationship and assignment creates). A
  value or code on an activity created in the same push is sent after the activity: `_resolve` maps the local
  `tasks.task_id` (and `UDFVALUE.fk_id`) to the server `ObjectId` the POST answered with (`KEY_TABLE`).
- **Local deletes**: a UDF value or code assignment of an activity deleted locally is dropped from the pending
  changes like its relationships and assignments (`ACTIVITY_VALUE_TABLES` / `_activity_of`).
- **Own push is not a change by others**: `_eppm_pushed_stamps` also names the activities touched through a UDF
  value (`fk_id`) or a code (`task_id`), so the pushed rows are not listed as someone else's edit afterwards.
- **Discard**: `_eppm_revert` restores the working copy from `pulled`: no value before -> delete the local row;
  a pending clear -> put the pulled value back; an assignment -> the pulled code (or no row). The revert writes
  an ordinary edit-log entry so the pending change cancels out.
- **Codes a pull gives you**: the XER export behind a pull carries only the codes already assigned. A code type
  or value that no pulled project uses is not in the working copy, and `p6_update_activity_codes` can only pick
  what is there; to assign a code the server has but no pulled activity uses, assign it in EPPM once and pull.
- The dry run keeps `risk = low` for these rows (no date is touched) and the safety report counts them as
  `extended`.

Tests (`tests/test_eppm_push.py`, fake REST server): `test_value_udf_push_sets_changes_and_creates`,
`test_value_udf_clear_deletes_the_value_on_the_server`,
`test_value_activity_code_push_assign_replace_and_clear`, `test_value_conflicts_refuse_the_whole_push`,
`test_value_discard_puts_the_working_copy_back`, `test_value_push_needs_the_extended_write_scope`,
`test_value_push_refuses_what_the_server_cannot_take`,
`test_value_push_on_an_activity_added_in_the_same_push`. `tests/test_eppm_pull.py`: the old refusals of
`p6_update_udfs` / `p6_update_activity_codes` are now the scope refusals.

Live check on the 25.12 test server (2026-12-23, 192.168.14.18:8206, project P6MCP-T01, ObjectId 369), through
the product's own tools (`p6_eppm_pull`, `p6_update_udfs`, `p6_update_activity_codes`, `p6_eppm_push`,
`p6_eppm_discard`): seven UDF types (Text, Double, Integer, Cost, Start Date, Finish Date, Indicator) and one
activity code type with three codes were created through REST; a pull brought 8 UDF values and 2 code assignments
into the working copy; 14 UDF changes (7 on A1000, 7 new on A1010) and 3 code changes (replace on A1000 and
A1010, clear on A1030) were pushed under `extended` -- dry run 18 calls, all `low`, no conflict, text `PUSH TO
srv`; apply `applied`, 18 sent, snapshot written, pending 0; REST readback: A1000 holds the seven new values
(indicator Yellow), A1010 the seven new values (Chinese text, indicator Blue), A1020's value deleted, A1000 /
A1010 / A1030 codes replaced / assigned / cleared. A second pull returned the same values (Chinese text, dates,
indicators). A local edit then overwritten on the server by REST -> dry run `would_refuse` with the conflict
`UDF MCP-L-Text of activity A1000 ... pulled '...', now '...'`; `p6_eppm_discard all` restored the working copy
and pending 0. Everything created for the test (14 UDF values, 7 UDF types, 2 code assignments, 3 codes, 1 code
type) was then deleted through REST and read back empty; the project still has its six activities, three WBS
nodes, three relationships and two resource assignments.

Not verified: `FT_CODE` UDFs, `UDF_G0`, UDF values on objects other than activities (WBS, resources, projects),
a concurrent delete of a UDF type on the server (planned as a conflict), Release 26, OCI / OAuth. A pull only
returns assigned codes, so a code that is in the server's code list but on no pulled activity could not be
assigned in this run (MEC 3177; ELE 3178 and CIV 3176 were used). The unit tests and the fake server verified
the rest.

## 19. Schedule options and out-of-sequence fixes in a push (live test server, 2026-12-23)

`p6_set_schedule_options` (PROJPROP `scheduling`) and `p6_fix_out_of_sequence` (relationship edits, or an
activity edit for `record_predecessor_progress`) now also work on the working copy of an EPPM server: the edit is
made locally as on any database and `p6_eppm_push` sends it with the same conflict check, two-step confirmation,
first-failure stop and snapshot as the other tables. Both need the `extended` write scope (`safety.TOOL_SCOPE`
already listed the two tools; `safety.TABLE_SCOPE` now lists `PROJPROP`), so a profile left at the default `plan`
refuses the edit at the tool and a push planned before the scope was lowered is refused again. Neither is in
`registry._eppm_refusal` any more. The out-of-sequence fix is an ordinary relationship edit: `change_type` and
`relax_lag` log `update_relationship` (PUT `/relationship`), `delete_link` logs `delete_relationship`
(DELETE `/relationship`), `record_predecessor_progress` logs `update_activity` (PUT `/activity`) -- all three calls
were already in the push.

### 19.1 REST `scheduleOptions`, measured on 25.12

- `GET /scheduleOptions?Filter=ProjectObjectId :eq: <pid>` answers one row per project **and signed-in user** (the
  row of the current user); the values come back as text (`"true"`, `"25.0"`, `"Retained Logic"`), and
  `MultipleFloatPathsEndingActivityObjectId` is absent when none is set.
- `PUT /scheduleOptions` takes a **JSON array** `[{...}]` (a single object is refused: 400 `Cannot deserialize ...
  ArrayList`). Each element must carry `ProjectObjectId` (int) and `UserObjectId` (int, from the GET row; without
  it the server answers 500 `Request failed.`). Only the changed fields are sent (partial update); the answer is
  `true`.
- Value types: a flag is a JSON boolean (a string is refused: 500), a number a JSON number, an enumeration the
  exact English text the GET answers (another spelling is refused: 400).

| local option (`PROJPROP scheduling`) | REST field | sent as |
|---|---|---|
| `sched_open_critical_flag` | `MakeOpenEndedActivitiesCritical` | boolean |
| `sched_lag_early_start_flag` | `StartToStartLagCalculationType` | boolean (Y = from early start) |
| `sched_use_expect_end_flag` | `UseExpectedFinishDates` | boolean |
| `sched_use_project_end_date_for_float` | `CalculateFloatBasedOnFinishDate` | boolean |
| `enable_multiple_longest_path_calc` | `MultipleFloatPathsEnabled` | boolean |
| `use_total_float_multiple_longest_paths` | `MultipleFloatPathsUseTotalFloat` | boolean |
| `level_all_rsrc_flag` | `LevelAllResources` | boolean |
| `level_within_float_flag` | `LevelWithinFloat` | boolean |
| `level_keep_sched_date_flag` | `PreserveScheduledEarlyAndLateDates` | boolean |
| `level_outer_assign_flag` | `IncludeExternalResAss` | boolean |
| `max_multiple_longest_path` | `MaximumMultipleFloatPaths` | integer |
| `level_float_thrs_cnt` | `MinFloatToPreserve` | integer |
| `level_outer_assign_priority` | `ExternalProjectPriorityLimit` | integer |
| `level_over_alloc_pct` | `OverAllocationPercentage` | number (`30` -> `30.0`) |
| `sched_outer_depend_type` | `IgnoreOtherProjectRelationships` | `SD_None` -> true, `SD_Both` -> false |
| `sched_float_type` | `ComputeTotalFloatType` | text: `FT_FF` -> `Finish Float = Late Finish - Early Finish`, `FT_SS` -> `Start Float = Late Start - Early Start`, `FT_Min` -> `Smallest of Start Float and Finish Float` |
| `sched_calendar_on_relationship_lag` | `RelationshipLagCalendar` | text: `rcal_Predecessor` -> `Predecessor Activity Calendar`, `rcal_Successor` -> `Successor Activity Calendar`, `rcal_24Hour` -> `24 Hour Calendar`, `rcal_ProjDefault` -> `Project Default Calendar` |
| `sched_retained_logic` + `sched_progress_override` | `OutOfSequenceScheduleType` | text: `(Y, N)` -> `Retained Logic`, `(N, Y)` -> `Progress Override`, `(N, N)` -> `Actual Dates` |
| `key_activity_for_multiple_longest_paths` | `MultipleFloatPathsEndingActivityObjectId` | the activity's server ObjectId (int); `0` clears it |

- **Out-of-sequence rule**: the two local flags are one REST field. The plan takes the server's current text as the
  starting pair and applies the flags the pending change carries; `(Y, Y)` is a state P6 25.12 stores (parity case
  prg-oos-both) but no `OutOfSequenceScheduleType` text is taken for it, so it is refused by the plan.
- **Key activity**: a JSON `null` is refused by the server (400 `Unable to convert value parameter (null) to valid
  ObjectId`); `0` clears it and the GET then answers no ObjectId. An activity added in the working copy is sent
  with its server ObjectId once it exists on the server (`id_map` of the manifest, or earlier in the same push).
  After a PUT of the ObjectId P6 25.12 leaves `MultipleFloatPathsEndingActivityShortName` empty, so the pull reads
  the key activity from `MultipleFloatPathsEndingActivityObjectId` when the short name is empty
  (`store.sched_values`, `SCHED_FIELDS` asks for both), and a pulled activity's working copy `task_id` is that
  ObjectId. The XER export of a cleared key activity writes `0`; `props._xer_sched_values` / `_xer_sched_export`
  / `_key_task` read `0` as none (no warning).
- **Not sent** (the plan refuses a change to them with "cannot be sent to P6 EPPM"): `limit_multiple_longest_path_calc`
  and `sched_setplantoforecast` (both in the working copy's SCHED_SPEC, no scheduleOptions field this push sends)
  and the leveling priority list `levelprioritylist` (`PriorityList`: readable, writing was not attempted).
  `check_options` (PROJPROP `schedule_check`, the Check Schedule thresholds of `p6_health_check`) are local only:
  not a pending change, no REST field; `p6_set_schedule_options` says so in `next`. `CriticalActivityFloatThreshold`
  and `CriticalActivityPathType` exist on the REST object but were not reliable on 25.12 (a PUT of 2.5 read back
  `0.0`, `Longest Path` read back `Critical Float`) and are not part of `SCHED_OPT`.
- **Planning** (`push._plan_sched`): one call per project, listed after the `TASKACTV` changes and before the
  relationship creations (`ORDER`); `risk` medium, so `reschedule_needed` is true (the server dates change with
  the next F9). For each changed option: server value == pulled value -> sent; == local value -> already done;
  anything else -> conflict (`{field}: pulled X, now Y on the server`) that refuses the whole push. The server's
  text is compared through `_sched_cur` in the same form `_sched_send` gives (bool, int, float, canonical text).
  `pending.PROJPROP_SENT` keeps `schedule_check` out of the pending changes. `p6_eppm_discard` restores the
  scheduling row from the pulled values (`_eppm_revert_sched`, an ordinary `set_schedule_options` edit log entry).

Tests (`tests/test_eppm_push.py`, fake REST server with a `PUT /scheduleOptions` that checks the body):
`test_sched_push_sets_the_options_the_rest_api_takes`, `test_sched_push_key_activity_and_out_of_sequence_pair`,
`test_sched_push_conflict_already_done_and_discard`,
`test_sched_push_refuses_what_the_rest_api_has_not_and_needs_extended`,
`test_fix_out_of_sequence_pushes_the_relationship_edit`, `test_sched_push_key_activity_survives_a_new_pull`.
`tests/test_eppm_pull.py`: `test_sched_values_reads_the_key_activity_from_the_object_id_when_the_short_name_is_empty`.
`tests/test_options_eps_xer.py`: `test_xer_sched_key_activity_zero_is_none`.

Live check on the 25.12 test server (2026-12-23, 192.168.14.18:8206, context p6ws, database P6EPPM, project
P6MCP-T01, ObjectId 369, signed-in user ObjectId 25), through the product's own tools (`p6_eppm_pull`,
`p6_set_schedule_options`, `p6_schedule_options`, `p6_eppm_push`, `p6_eppm_status`, `p6_eppm_discard`,
`p6_out_of_sequence`, `p6_fix_out_of_sequence`) with a REST readback after each push:

- the server's row was saved first; a pull at `extended` scope brought the original values into the working copy;
- one `p6_set_schedule_options` call changed all 19 REST-mapped options and the key activity (A1020) -- 20 changed
  options, pending `PROJPROP:369:scheduling` with 20 fields; dry run: no refusal, 1 call, risk
  `{low 0, medium 1, high 0}`, `reschedule_needed` true, `write_safety.needed_scope` extended, confirmation text
  `PUSH TO srv`; apply: `applied`, sent `["schedule options of project P6MCP-T01"]`, pending 0; REST readback: all
  20 values as sent (`ComputeTotalFloatType` `Start Float = Late Start - Early Start`, `RelationshipLagCalendar`
  `24 Hour Calendar`, `OutOfSequenceScheduleType` `Progress Override`, `MakeOpenEndedActivitiesCritical` true,
  `MultipleFloatPathsEnabled` true, `MultipleFloatPathsEndingActivityObjectId` `35847`, `MaximumMultipleFloatPaths`
  `5`, `OverAllocationPercentage` `30.0`, `MinFloatToPreserve` `3`, `ExternalProjectPriorityLimit` `7`,
  `StartToStartLagCalculationType` false, `IgnoreOtherProjectRelationships` true, `LevelAllResources` false,
  `LevelWithinFloat` true, `UseExpectedFinishDates` false, `PreserveScheduledEarlyAndLateDates` false,
  `IncludeExternalResAss` true, `CalculateFloatBasedOnFinishDate` false, `MultipleFloatPathsUseTotalFloat` false);
  `MultipleFloatPathsEndingActivityShortName` stayed empty;
- a new pull (REST route) showed all 20 values again, key activity A1020 read from the ObjectId, no warning;
- discard: 4 options edited locally (key activity none, `FT_FF`, retained logic Y, overallocation 25.0) -> pending
  4 fields -> `p6_eppm_discard(["PROJPROP:369:scheduling"])` (dry run, then apply) -> pending 0, the working copy
  holds `FT_SS`, A1020, `(N, Y)`, `30.0` again, the server row unchanged (GET);
- scope: `sched_float_type` edited under `extended`, the profile then set to `plan` -> dry push `would_refuse`,
  `needed_scope` extended, reason `1 change(s) need the extended write scope ... schedule options of project
  P6MCP-T01 ...`, no token; the edit tool itself refused at `plan` scope; back to `extended`, discard all -> pending 0;
- out-of-sequence: the test project has no out-of-sequence link (`p6_out_of_sequence` total 0), so
  `p6_fix_out_of_sequence(fix="change_type")` answered `unchanged` ("No out-of-sequence link in P6MCP-T01: nothing to
  fix."), pending 0;
- restore: `p6_set_schedule_options` with the original 19 options and key activity `none` -> 20 changed -> one PUT
  -> REST readback equal to the saved row in every field (diff empty), pending 0; a new pull shows the original
  values (`(none)`, `FT_FF`, retained logic Y / progress override N, 25.0 ...), no warning, pending 0. The only
  calls this check sent to the server were three `PUT /scheduleOptions`; no activity, relationship or other row was
  written.

Not verified live: the push of a real out-of-sequence fix (the project has no out-of-sequence link: that needs
progress data; the fake server test covers the relationship edit), the `PriorityList` write, `limit_multiple_longest_path_calc`
and `sched_setplantoforecast` (no REST field sent), Release 26, OCI / OAuth. The unit tests and the fake server
verified those parts.
