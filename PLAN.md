# Claude ↔ LightWave 2019 MCP connector — build plan

## Item hierarchy query (ROADMAP.md item 7) — DONE

User asked for a way to understand an object's existing parent/child
(and rigging-relevant IK target/goal/pole) relationships before rigging
on top of it. Found the real API the same way as items 1b/1c/6 - fetched
NewTek's official Python SDK docs live rather than guessing
(`static.lightwave3d.com/sdk/2015/python/globaliteminfo.html` - the
`docs.lightwave3d.com` 2025 docs didn't have this specific page indexed,
but the 2015 static docs cover the same `LWItemInfo` class already
proven safe in this project). Confirmed real methods: `parent(item)`,
`target(item)`, `goal(item)`, `pole(item)`, each returning an item ID or
`LWITEM_NULL`.

Shipped `lw_get_hierarchy` (via a new `get_hierarchy` query in
`lw_mcp_ring.py`). Each relationship ID is resolved to a name via a
second `LWItemInfo.name()` call so the response matches every other
query's convention of reporting names, not raw IDs.

**Live-verified with a real relationship, not just an empty scene:**
queried a flat scene (`Light`, `Camera`, no parents) and got `parent:
null` for both, as expected. Then created `ParentTest`/`ChildTest`
nulls and tried to reparent via `lw_run_command("ParentItem",
["ParentTest"])` after `SelectItem("ChildTest")` - **this did NOT
work**: re-querying showed `ChildTest.parent` still `null`, and the
Motion Options panel confirmed `Parent Item: (none)`. Root cause not
yet investigated (worth a follow-up if this connector needs to *write*
parenting, not just read it - possibly needs an item ID rather than a
name, or a different command entirely). Set the parent for real via the
Motion Options panel's "Parent Item" dropdown instead, then re-queried:
`lw_get_hierarchy` correctly returned `{"name": "ChildTest", "parent":
"ParentTest", ...}`. The read side is proven correct against ground
truth; the write side for parenting specifically is not yet solved.

**Deliberately out of scope this round:** bone chain traversal
(`LWItemInfo.first(LWI_BONE, object)` / `next()`) - the live scene had
no boned object to safely verify traversal against, and this project has
a real precedent (`LWChannelInfo`/`nextGroup`) for an SDK traversal call
crashing Layout, so it wasn't shipped un-tested. Follow-up once there's
a real rigged object to test against.

## Render / camera automation (ROADMAP.md item 6) — DONE

The real problem here was never "how do I trigger a render" - RenderFrame/
RenderScene are ordinary native commands, already reachable via
lw_run_command. It was that every command sent through this project's
Command Port client is one-way UDP fire-and-forget (confirmed by reading
`CommandPort._send_command` in `lwcommandport/__init__.py` - it only ever
calls `sendto()`, nothing reads a response), so firing a render command
and assuming it succeeded/finished would just be guessing, which is
exactly what this roadmap item said to avoid.

**Found the real completion signal via NewTek's official docs, not more
live probing.** No docs ship with this 2019.1.5 install, so fetched
docs.lightwave3d.com's 2025 Python SDK reference live (same fetch
pattern that worked for item 1b/1c's `LWItemInfo.param`) and found the
Frame Buffer handler class (`lwsdk.IFrameBuffer` /
`FrameBufferFactory`) - LightWave's actual plug-in architecture for
"Render Display" servers. Real engine-driven callbacks, not polling:
`open(width, height)` when a render session begins, `write()` per
scanline, `close()` when it's complete, `pause()` only during
interactive (F9/manual-advance) renders, not automatic ones.

Shipped `lw_mcp_render_monitor.py`, a Frame Buffer plug-in that ignores
actual pixel data and just records lifecycle state
(`{"rendering": bool, "frame_count": int, "width", "height", "updated"}`)
to `_mcp_render_status.json` on open()/close(). Extended `lw_mcp_ring.py`
with a `get_render_status` query that reads that file and returns it
over the already-proven LWComRing read path - no second polling
mechanism needed. New tools: `lw_render_frame`, `lw_render_scene`,
`lw_abort_render`, `lw_get_render_status`, `lw_set_camera_resolution`
(wraps `FrameSize` - confirmed this is a scene-wide render global in
LightWave, not literally a per-camera setting, despite the name).

**One real wrinkle, discovered live rather than assumed:** LightWave has
no networked way to select which Frame Buffer plug-in is the active
Render Display (`SetRenderDisplay`/`RenderDisplayOptions` take no
arguments per the local command list) - it's chosen once via Render
Properties > General tab > "Render Display" dropdown. Same one-time
manual-UI-step pattern this whole project already leans on for Master
Plugins activation. Confirmed via the dropdown itself listing "LW MCP
Render Monitor" right alongside the built-in options once the plug-in is
loaded, so at least the registration side needs zero guessing.

**Live-verified twice, end to end:**
1. Manually via `lw_run_command("RenderFrame")` before the new server.py
   tools were loaded (Claude Desktop hadn't been restarted yet):
   `_mcp_render_status.json` went from not-existing, to
   `{"rendering": true, "frame_count": 1, "width": 1280, "height": 720}`
   the instant the Render Status dialog appeared, to
   `{"rendering": false, "frame_count": 1}` the instant "Continue" was
   clicked to dismiss it.
2. After restarting to load the new tools: `lw_set_camera_resolution(640,
   360)` -> confirmed 640x360 in the Render Status dialog ->
   `lw_render_frame(frame=0)` -> `lw_get_render_status()` returned
   `rendering: true` with matching width/height while the dialog was still
   up -> dismissed it -> `lw_get_render_status()` returned `rendering:
   false`. Real state read from the render engine's own callbacks, not a
   timer or guess.

Not yet tested: multi-frame `RenderScene` (whether frame_count increments
once per frame or the open/close cycle behaves differently for
animations - the docstring in lw_mcp_render_monitor.py calls this out as
an open question worth checking before relying on frame_count for
progress-bar-style tracking across a whole animation render).

## Animation helper tools (ROADMAP.md item 4) — DONE

Shipped `lw_set_keyframe(name, frame, position=None, rotation=None,
scale=None)` in `server.py`, wrapping the by-hand sequence
(`SelectItem` → `GoToFrame` → `Position`/`Rotation`/`Scale` → `CreateKey`)
into one call. All five native commands were already proven-reachable via
`lw_run_command`, so this was API design, not new SDK territory.

Live-verified end to end on a fresh Null (`AnimTest`, recreated via
`lw_create_null` after the prior session's scene was lost to a Layout
restart):

- `lw_set_keyframe("AnimTest", frame=0, position=[0,0,0])`
- `lw_set_keyframe("AnimTest", frame=30, position=[5,5,5])`

Confirmed via screenshot at three scrubbed timeline positions, not just
the tool's own "success" response:
- Frame 0: Position readout `0m, 0m, 0m`, item at the origin.
- Frame 30: Position readout `5m, 5m, 5m`, with a visible motion path
  from the origin.
- Frame 15 (midpoint): Position readout `3.104m, 3.104m, 3.104m` - not
  the linear midpoint (2.5), consistent with Layout's default TCB spline
  interpolation kicking in between the two keys. This is the real proof:
  the item is animating between keyframes, not just being
  written to twice.

One documented unit mismatch: `lw_set_keyframe`'s `rotation` argument is
in degrees (Layout's native command-line/UI convention, confirmed live -
values entered here show unchanged in the Motion Options panel), while
`lw_get_transform`'s rotation reading is in radians (the `LWItemInfo` SDK
global's convention). Not a bug, just two different native conventions
on the write side vs. the read side - noted in both tools' docstrings.
(Since changed: the read tools convert, see "Rotations read back in degrees".)

## Modeler read path (ROADMAP.md item 5) — researched, confirmed blocked

**Finding: there is currently no known way to get query answers out of a
running Modeler session over the network.** This is a real, well-evidenced
architectural limitation, not a bug in this project's code - confirmed
using NewTek's own bundled sample plugin, not just ours.

Modeler has no Master-plugin/`LWComRing` equivalent at all - confirmed via
`Glob` against the local install: `support/plugins/scripts/Python/Modeler/`
only has a `CommandSequence` folder, no `Master` folder, and NewTek's SDK
docs (docs.lightwave3d.com) confirm Modeler's Python plugin architecture is
`CommandSequence`-only. The natural next idea - since a `CommandSequence`
plug-in registers as an ordinary invocable command, and
`modeler_run_command` already proves arbitrary *native* command names are
invocable over Modeler's Command Port - was to invoke a custom
`CommandSequence` plug-in the same way, passing a query string as its
trailing argument (`mod_command.argument`, confirmed to exist and carry
trailing text via a public third-party plug-in,
github.com/heimlich1024/OD_CopyPasteExternal) and have it answer via a
response file, exactly like the Layout read path but without needing a
persistent listener.

**This does not work.** Live-tested three ways, all failed identically -
no exception, no error dialog, just silence:
- `modeler_ping()` (routed through `_send_command` via the wrapped
  `Modeler` class) - timed out, and `_mcp_modeler_debug.log` was never
  created, meaning `process()` never ran.
- Raw UDP packets sent directly from Modeler's own PCore Python console
  (`socket.sendto(b'LW_MCP_ModelerQuery ping', ('localhost', 9736))` and a
  quoted-display-name variant `"LW MCP Modeler Query" ping`) - `sendto()`
  itself succeeded (returned the byte count, no exception), but the debug
  log still never gained a new line.
- The exact same test against **NewTek's own bundled sample plug-in**
  (`support/plugins/scripts/Python/Modeler/CommandSequence/
  enumerate_surfaces.py`, registered factory ID `LW_PyEnumSurfaces`) via
  raw socket - no observable effect either.

Meanwhile, invoking our plug-in through the UI (Utilities > Additional >
"LW MCP Modeler Query") worked immediately and correctly - `process()`
ran, `mod_command.argument` was empty as expected for a menu click, and
the response file was written. So the plug-in code itself is correct; the
network Command Port specifically does not route to it.

**Conclusion:** despite the `--command-port` documentation's description
("feed LightWave Command Sequence commands directly into the
application"), the network Command Port for both Layout and Modeler
appears to only reach LightWave's native/compiled command table - not
Python-registered plug-in commands. This is the exact same failure mode
that ruled out Layout's very first read-path attempt (`CommandInput
LW_MCP_Query ping` → `"Unknown command"`, documented above) - except for
Modeler there is no known `LWComRing`-style escape hatch, since Modeler
has no persistent Master-plugin architecture at all. Every avenue found
in the SDK docs and every bundled sample either issues commands
*from within* an already-running plug-in (`lookup`/`execute`/`evaluate`,
requires already being invoked some other way first) or requires the
same blocked network invocation to get started.

**Practical alternative, not a true "live" read path:** since Modeler
objects are ordinary `.lwo` files, an external client can already inspect
point/poly counts and surface names by loading the saved file directly
(bypassing Modeler's Python API entirely) - this is exactly how `TestBox.lwo`
was independently useful for testing the surface query in item 1c. This
only reflects saved state, not in-memory unsaved edits, so it's a
real but limited substitute, not a real-time query mechanism.

`lw_mcp_modeler_query.py` and the `modeler_ping`/`modeler_get_object_info`
tools are left in place since they work correctly when invoked from
inside Modeler (e.g. manually, or possibly from a future in-process
bridge) - just not from an external network client as originally hoped.

## Item transform + surface query (ROADMAP.md items 1b/1c) — DONE

**Resolved.** Tracked down NewTek's real SDK docs (etwright.org/lwsdk,
mirrored from the official SDK - the local install ships no headers) and
found real-world working Python plugin code on GitHub
(heimlich1024/OD_CopyPasteExternal) to confirm exact Python calling
conventions. Two real findings unblocked both items without ever going
back through `LWChannelInfo`:

- `LWItemInfo` already has a **direct** `param(item, param_type, time)`
  call for position/rotation/scale (`LWIP_POSITION`/`LWIP_ROTATION`/
  `LWIP_SCALING`) - documented in the C SDK
  (etwright.org/lwsdk/docs/globals/iteminfo.html) and confirmed via a
  real third-party Python plugin's usage pattern
  (`item_info.param(item_id, type, time)` returning the vector directly,
  matching the pattern already proven for `LWCameraInfo`/`LWLightInfo`
  in this file). This completely avoids `LWChannelInfo`/`nextGroup`,
  which is the crash confirmed below. Implemented as `_get_transform()`
  / `lw_get_transform`.
- `LWSurfaceFuncs().byName(surfname, objname)` and `.getFlt(surf,
  channel)` were confirmed via the same real-world plugin code to
  return plain Python lists/floats in the SWIG binding (not the C
  pointers the doc describes). Implemented as `_get_surface_info()` /
  `lw_get_surface_info`.

**Both confirmed live, end to end, with no crashes:**
- `lw_get_transform("TransformTest")` returned the correct default
  transform (`position [0,0,0]`, `rotation [0,0,0]`, `scale [1,1,1]`);
  after moving the item with `lw_run_command("Position", [1.5, 2,
  -0.5])`, a re-query correctly returned `position [1.5, 2.0, -0.5]` -
  proof this reads real live state, not just defaults.
- `lw_get_surface_info("Default")` against a real object (`TestBox.lwo`,
  a unit box built in Modeler and loaded into Layout for this test)
  returned sensible real values: `color_rgb [0.502, 0.502, 0.502]`,
  `diffuse 1.0`, `specularity 0.5`, `glossiness 0.4`, `transparency
  0.0`, `reflection 0.0`, `smoothing -1.5625`. The `smoothing` value's
  sign/exact meaning under the newer Principled BSDF shading model
  isn't fully decoded (magnitude is close to the ~89.5° smoothing angle
  shown in the Surface Editor, in radians) - flagged as a minor open
  question, not a blocker; the mechanism itself is proven safe and
  working.

The diagnostic `_probe_channels`/`lw_probe_channels` stub (crash
writeup below) and `_probe_surf_constants`/`lw_probe_surf` are now
superseded by the real tools and can be removed in a future cleanup
pass, but are left in place for now since they're harmless.

## LWChannelInfo crash (root cause of the original block, kept for the record)

`lwsdk.LWChannelInfo().nextGroup(...)` is the documented way to walk an
item's animation channels (position/rotation/scale live under one
"group" per item). Live probing found real, reproducible problems:

- `nextGroup(None)` (one arg, matching the SDK doc's example) raises
  `LWChannelInfo_nextGroup() takes exactly 3 arguments (2 given)` -
  confirming the doc is wrong about arity for this build; the real
  signature needs a second positional argument.
- `nextGroup(target, None)`, passing a real item ID (obtained from
  `LWItemInfo`, a SWIG object of type `NodeID`) as that second argument,
  **reproducibly crashes the entire Layout process** - no Python
  exception, no traceback, the debug log simply stops after logging
  "about to call nextGroup(target, None)". Confirmed twice, each time
  requiring a full process/machine restart to recover (the second
  occurrence left Layout in a state where even Quit triggered LightWave's
  native crash-reporter dialog). This is almost certainly a native/SWIG
  crash from passing the wrong ID type - `LWChannelInfo` most likely
  expects a different kind of handle (e.g. a channel-group ID) than the
  `NodeID` that `LWItemInfo` hands back, and the binding doesn't
  type-check before dereferencing.
- There is no `LWChannelInfo` C header shipped with this install to
  confirm the real expected argument types (only Python-only headers -
  numpy, PySide, shiboken, win32com - were found anywhere under the
  install directory). Guessing further risks more crashes.

**Decision: stopped guessing.** `_probe_channels()` in `lw_mcp_ring.py`
is now a safe stub - it resolves the target item and returns its ID
plus an explanation, without calling `nextGroup`. Confirmed live (see
below) that this stub is completely safe: repeated calls do not crash
or destabilize Layout. Real transform queries are blocked until NewTek's
actual SDK docs/headers for `LWChannelInfo` can be consulted, or until
someone finds a working reference sample (the same way the read path
itself was eventually solved via NewTek's bundled `command_port_test.py`
rather than guesswork).

**Two operational lessons from chasing this, worth remembering for any
future LightWave MCP debugging session:**

1. **Zombie Layout processes.** Multiple `Layout.exe` processes can run
   at once silently, and an old background one can stay bound to the
   Command Port and keep answering UDP queries with stale scene state
   and stale plugin code, while the window you're actually looking at
   and interacting with is a completely different, disconnected
   process. This produced a long, confusing detour (phantom items in
   query responses that didn't exist in the visible Scene Editor). If
   query results ever look stale or impossible, check Task Manager for
   more than one `Layout.exe` before doubting the code.
2. **"Remove" in Master Plugins doesn't fully deregister a plugin.**
   Repeated Add/Remove cycles during iteration created many duplicate
   entries in Layout's internal plugin catalog (visible in Utilities >
   Edit Plugins, grouped by category - accumulated ~10 stale entries
   this session: Diag through Diag6, Master, Ring through Ring3). Full
   removal requires selecting the entry in **Edit Plugins** (not Master
   Plugins) and clicking **Delete**. Separately, Layout persists "should
   this identifier be active" state at the *application* level, not the
   scene level - a fresh Layout launch after a full machine restart
   prompted "Plug-in Missing: No plug-in of type MasterHandler found
   with name LW_MCP_Ring4. Would you like to load it from disk?",
   confirming this survives across sessions independent of any scene
   file.

Also observed, not fully root-caused: `inst_acquire()`/`ringAttach()`
firing for a freshly-registered Master Plugin is intermittent in this
environment - sometimes the debug log shows the class instantiated but
never followed by "ringAttach called", with no clear trigger. Toggling
the "On" checkbox does not reliably fix it. The only workaround found is
repeating Remove → Add Plugins → reselect-from-dropdown until one
attempt works (usually within 1-3 tries). Current final verified state:
this cycle succeeded, and `lw_ping`, `lw_get_scene_info`, `lw_probe_surf`,
and the now-safe `lw_probe_channels` were all confirmed live against a
freshly-restarted Layout with no crash. Notably, `lw_probe_channels`'s
`target_id` field for a real Null item resolves to a SWIG object of type
`NodeID` (`<Swig Object of type 'NodeID' at 0x...>`) - concrete evidence
for the type-mismatch theory above, and a useful starting point if
`LWChannelInfo`'s real expected ID type is ever tracked down.

**Surface/material query (ROADMAP.md item 1c) is now done too** - see
the "DONE" section above. It turned out not to need `LWChannelInfo` at
all (surfaces have their own dedicated `LWSurfaceFuncs` global), so it
was never actually at risk from the crash above - it was just
sequenced behind item 1b out of caution until a working docs-first
approach was proven.

## Modeler write path (ROADMAP.md item 2)

Confirmed live end to end. Modeler uses a completely different
enable mechanism than Layout - not `lwsdk.LWCommandPort().enable()`, but
`lwsdk.ModCommand()` + looking up and executing a native command called
`"ENABLECOMMANDPORT"` (see `lw_enable_modeler_command_port.py`, adapted
from NewTek's own bundled sample). Two real findings from getting this
working:

- **Modeler treats single-file plug-ins differently than Layout.**
  Loading via Add Plugins only *registers* it as a "Modeling Command" -
  unlike Layout's Generic single-shot scripts, it does not run
  automatically. It has to be separately invoked afterward via
  Utilities > Additional > (the script's name, alphabetical in a long
  list).
- **`ModCommand.execute()`'s reported result code is unreliable.**
  Enabling the port returned `result=0` ("failure" per NewTek's own
  sample comment) both when the port was free and when it was
  already successfully bound and listening. Confirmed via a UDP
  bind-conflict test (the same ground-truth trick used earlier to debug
  Layout's Command Port) that the enable actually succeeded regardless
  of what the return code said - the title bar showing `(CP: 9736)` is
  the reliable signal, not the result code. This is a third confirmed
  bug/inconsistency in this SDK build's Python bindings, alongside
  `LWMessageFuncs.info()`'s arg count and `IMaster.__init__`'s arg count.

`modeler_run_command` in `server.py` mirrors `lw_run_command`, using the
previously-unused `Modeler` class in `lwcommandport/modeler/__init__.py`
(mesh cleanup, extrude/clone/array tools, booleans, file ops). Confirmed
live via the real MCP tool: sent `command="new"`, Modeler's title bar
changed from "Unnamed" to "Unnamed 1", confirming a real new object
layer was created.

**Not yet done: Modeler reads.** Modeler's plugin architecture
(`CommandSequence`) is different from Layout's Master-plugin model that
`LWComRing` uses for reads - see ROADMAP.md item 5 for what's still
open.

## Current status (tested live against a running Layout 2019.1.5)

**Writes: working, verified, twice over.** `lw.AddNull(...)` sent over UDP
to LightWave's Command Port produces a real Null item in the live scene -
confirmed visually via screenshot, including a from-scratch clean-session
retest (`CleanTest1`/`CleanTest2`, both showed up in the Scene Editor).
`lw_run_command` in `server.py` generalizes this to any of the ~800 native
commands in the bundled `lwcommandport` client.

Note: an earlier round of testing appeared to show writes silently
failing (no items appearing despite "success" responses). Root cause was
NOT a code bug - the Layout session itself had hung (stuck PCore Console,
unresponsive dialogs, Add Plugins silently not executing anything). A
clean Layout restart immediately fixed it. If writes ever appear to stop
working, suspect a hung session before suspecting the connector.

**Reads: now working.** Two earlier approaches were tried and both ruled
out by direct testing:

1. Registered Generic-class plug-in (`lw_mcp_query.py`), invoked by name
   via `CommandInput LW_MCP_Query ping`. Result every time: `Unknown
   command: "LW_MCP_Query"`. LightWave's command resolver only recognizes
   native/compiled commands (like AddNull) - Python `IGeneric` plug-ins
   aren't added to that namespace.
2. Master-class plug-in (`lw_mcp_master.py`) listening for
   `LWEVNT_COMMAND`, per the SDK doc's own `master.html` example.
   Confirmed via debug log that this event never fires for Command Port
   traffic at all (fires for ordinary UI actions only).

**The working mechanism: `LWComRing`.** Found in NewTek's own bundled
sample, which ships with every LightWave 2019.1.5 install:
`support/plugins/scripts/Python/Layout/Master/command_port_test.py`.
A Master plug-in holds an `lwsdk.LWComRing()` instance and calls
`ringAttach(lwsdk.LW_PORT_COMMAND_PORT, self, self.ring_event)` in
`inst_acquire()`. Command Port traffic arrives at `ring_event(...)` with
`event_code == 0`, decoded via `self._comring.decodeData(('s:256',),
event_data)`. Messages are expected wrapped as `"{Topic} message"`.

This is implemented in `lw_mcp_ring.py`, listening for topic `"MCP"`.
Confirmed live: after loading and activating it, sending
`Ring("MCP", "ping")` produced a real `ring_event` callback (captured in
`_mcp_ring_debug.log`).

**A real bug found along the way, in NewTek's own bundled client
library:** the `Ring(topic, command)` method in
`lwcommandport/__init__.py`, under Python 3, did:
```python
command = "{{0}} {1}".format(topic, command)
```
Doubled braces in `str.format` escape to a literal brace rather than
substituting - so this produces the literal string `"{0} ping"` instead
of `"{MCP} ping"`. Confirmed live via the debug log showing
`raw='{0} ping'`. Fixed to `"{{{0}}} {1}".format(topic, command)` (three
braces before, two after - correctly escapes to one literal `{`/`}`
around the substituted topic).

Also fixed two earlier real bugs found via live tracebacks:
- `lwsdk.LWMessageFuncs().info(text)` actually requires two arguments
  (`info(text, None)`), despite the SDK doc's own example showing one.
- `lwsdk.IMaster.__init__` is called by the factory as `klass(context)`
  (one arg), despite the SDK doc's own example showing
  `__init__(self, context, count)`.
These all suggest the local docs (and the bundled sample client code)
are somewhat out of sync with this LightWave build/Python version - worth
remembering if more of this surfaces.

## Setup for the read path (per fresh Layout session)

1. Utilities → Plugins → Add Plugins → `lw_mcp_ring.py`.
2. Utilities → Master Plugins → "Add Layout or Scene Master" dropdown →
   select "LW MCP Ring" (shows as "Claude MCP Command Port Ring
   listener") → confirm its "On" checkbox is ticked.
3. Restart the `server.py` MCP process (i.e. restart Claude Desktop) at
   least once after pulling this fix, so it picks up the corrected
   `lwcommandport/__init__.py` - it's imported once at process start and
   caches the old buggy version otherwise. Note: closing/reopening the
   Claude Desktop window is not enough to restart the underlying MCP
   subprocess on Windows - use Task Manager to End Task every "Claude"
   process, then relaunch.

**CONFIRMED LIVE END TO END** via the real `lw_ping` and `lw_get_scene_info`
MCP tools after this restart: `lw_ping` returned `"pong"`, and
`lw_get_scene_info` correctly returned the live scene's actual item list
(`CleanTest1`, `CleanTest2`, `Light`, `Camera`) - both nulls created
earlier in this same session via `lw_create_null`. Full read+write round
trip is proven working, not just theorized.

## Read path, round 2: selection, camera, light (ROADMAP.md item 1)

Added `lw_get_selection`, `lw_get_camera_info`, `lw_get_light_info` -
all confirmed live via the real MCP tools after a server restart. Found
the exact method signatures by writing three small throwaway probe
plug-ins (`lw_mcp_diag.py`, `diag2`, `diag3` - safe to ignore/leave
unloaded, kept only as a record of what was tried) that dumped live
`dir(lwsdk)` results and tested real method calls against the actual
scene, rather than guessing from static docs:

- `LWItemInfo().selected(item)` → 0/1, the reliable selection signal.
  Important: `flags() & LWITEMF_SELECTED` looked plausible from the name
  but is **not** reliable - tested live, returned the same flags value
  (37) for every item regardless of actual selection state.
- `LWCameraInfo`/`LWLightInfo` split into two calling conventions:
  non-animated properties take just the item ID (`resolution(id)`,
  `falloff(id)`, `type(id)`), while animatable ones need a second `time`
  argument (`focalLength(id, time)`, `color(id, time)`, etc.) - confirmed
  working with `time=0.0`.
- `LWLightInfo().color()` returns a `PCore::Vector` SWIG object, not
  JSON-serializable directly - converted via `.x`/`.y`/`.z`.

**Open limitation:** `time=0.0` means these evaluate at scene start, not
LightWave's live playhead position. There's no confirmed way yet to
query the actual current time from Python - fine for non-animated
cameras/lights, wrong for animated ones. See ROADMAP.md.

**Descoped, promoted to their own roadmap items:** item transform
(position/rotation/scale - needs `LWChannelInfo` group/channel
traversal with an unclear iteration-end sentinel) and surface/material
info (needs `SURF_*` constants not yet found via introspection).

## Files

- `lw_enable_command_port.py` — run once inside Layout to turn on the
  Command Port. Working.
- `lw_mcp_ring.py` — the working read-path Master plug-in (LWComRing).
  Must be both loaded (Add Plugins) and activated (Master Plugins panel)
  each fresh Layout session.
- `server.py` — external MCP bridge server. `lw_run_command`,
  `lw_create_null`, `lw_ping`, `lw_get_scene_info`, `lw_get_selection`,
  `lw_get_camera_info`, `lw_get_light_info`, and `modeler_run_command`
  all work now (reads require `lw_mcp_ring.py` to be active - see
  above; `modeler_run_command` requires
  `lw_enable_modeler_command_port.py` to have been run in Modeler).
- `lw_enable_modeler_command_port.py` — run once inside Modeler (via Add
  Plugins, then Utilities > Additional - see above for why it's two
  steps) to turn on Modeler's Command Port on 9736. Working, confirmed
  live.
- `lw_mcp_diag.py`, `lw_mcp_diag2.py`, `lw_mcp_diag3.py`,
  `lw_diag_modeler_cp.py` — throwaway live-introspection probe plug-ins
  used to find the real method signatures/behavior documented above. Not
  needed going forward; safe to ignore or unload.
- `lw_mcp_ring.py`'s `_probe_channels()` / `server.py`'s
  `lw_probe_channels` — temporary, safe (crash-disabled) diagnostic for
  the blocked `LWChannelInfo` transform query above. Returns the
  resolved item ID and an error explaining the block, does not call
  `nextGroup`. To be replaced by a real `lw_get_transform` once a safe
  calling convention is found.
- `lw_mcp_ring.py`'s `_probe_surf_constants()` / `server.py`'s
  `lw_probe_surf` — lists `SURF_*` constants from `lwsdk` (confirmed
  live, ~48 found, e.g. `SURF_COLR`, `SURF_DIFF`, `SURF_REFL`,
  `SURF_TRAN`). Never implicated in any crash. Still needs live
  `LWSurfaceFuncs().byName()`/`getFlt()` probing to become a real
  `lw_get_surface_info` tool (item 1c).
- `lwcommandport/` — NewTek's official Command Port client, copied from
  the LightWave install, with one bug fixed (`Ring()`'s Python 3 topic
  formatting - see above). This is what makes both writes and reads work.
- `lw_mcp_master.py` — superseded Master-class plug-in with the
  LWEVNT_COMMAND attempt for reads. Confirmed dead end, kept for
  reference/history only. Do not load.
- `lw_mcp_query.py` — superseded Generic-class plug-in, the first (also
  unsuccessful) attempt at reads. Kept for reference/history only. Do not
  load.
- `lw_socket_master.py` — superseded very first draft (custom TCP socket
  server, relied on a tick event that doesn't exist). Do not load.
- `lw_diag_items.py`, `lw_diag2.py` — throwaway diagnostics used while
  chasing the hung-session issue above. Not needed going forward.
- `README.md` — setup/testing instructions.

## Setup (current, full read+write path)

1. In Layout: Utilities → Plugins → Add Plugins → `lw_enable_command_port.py`
   (runs once automatically, enables Command Port on 9735 - title bar
   should show `(CP: 9735)`).
2. Utilities → Plugins → Add Plugins → `lw_mcp_ring.py`, then Utilities →
   Master Plugins → "Add Layout or Scene Master" → "LW MCP Ring" (make
   sure "On" is checked).
3. `pip install "mcp[cli]"`.
4. Add `server.py` to Claude Desktop's MCP config, restart Claude Desktop
   (needed at least once after this fix, to pick up the corrected
   `lwcommandport/__init__.py`).
5. Ask Claude to call `lw_create_null`, `lw_run_command`, `lw_ping`, or
   `lw_get_scene_info` - all confirmed working as of this write-up
   (`lw_ping`/`lw_get_scene_info` verification pending the Claude Desktop
   restart in step 4 taking effect - see PLAN.md status above).

## ParentItem argument format (ROADMAP.md item 8, closing the item 7 gap)

Session goal: solve the previously-documented gap where `ParentItem`
via `lw_run_command` did not actually reparent items, confirmed only
readable via the UI-set relationship. Live LightWave 2019.1.5 was
available this session (a real Layout process, both Command Port and
`lw_mcp_ring.py` active), so this was investigated with real
round-trips rather than more static guessing.

**Wrong theories tested and ruled out live, in order:**

1. *Hidden modal requester.* Many LightWave generic commands pop a
   dialog when they can't parse their argument, and a network-invoked
   command can't dismiss it. Ruled out: took a screenshot of Layout
   immediately after sending `ParentItem` - no dialog, just the normal
   viewport, status bar showing `Current Item: ChildTest`, `Sel: 1`.
2. *Needs a UI redraw to flush a queued scene-graph rebuild.* A first
   test appeared to succeed - after the user opened Scene Editor,
   `lw_get_hierarchy` showed `ChildTest.parent: "ParentTest"` where it
   had shown `null` moments before. Tested the theory directly: created
   a second pair (`ParentTest2`/`ChildTest2`), sent the same
   `SelectItem`/`ParentItem` sequence, then asked the user to click once
   in the viewport (a trivial redraw trigger) and re-checked. Still
   `null`. Ruled out.
3. *Just needs more elapsed real time.* Polled `lw_get_hierarchy`
   repeatedly across a couple of minutes with no further action. Still
   `null` for the second pair throughout. Ruled out.
4. *The apparent first "success" was real.* Directly contradicted by
   the user: "it didn't work. I parented the items myself." - meaning
   the Scene Editor screenshot that appeared to show `ChildTest` nested
   under `ParentTest` was the user manually dragging it while looking at
   that panel, not the network command taking effect. The untouched
   second pair staying `null` the whole time is independent confirmation
   of the same thing. Real lesson: a single apparent success right after
   a UI interaction, with no isolated control case, is not evidence -
   this cost real time before the fresh, untouched `ParentTest2`/
   `ChildTest2` pair caught it.

**Root cause, found via Utilities > Commands > Cmd History:** this
panel logs the literal native command LightWave runs for any action,
UI-driven or network-driven. Asked the user to open it, then manually
reparent a pair via Motion Options (the same manual method already
proven to work, used originally to verify the read side). The log
showed:

```
ParentItem 10000000
SelectItem 10000000
```

A plain numeric ID, not a name. Meanwhile this connector's own failed
network attempts (`SelectItem Camera` then `TargetItem ChildTest`,
testing whether the failure was `ParentItem`-specific or affected the
whole "reference another item" command family) logged as:

```
TargetItem 0
```

Confirming `TargetItem` fails identically to `ParentItem` - not a
`ParentItem`-specific bug, but a shared argument-parsing convention
across this command family (`ParentItem`, `TargetItem`, `GoalItem`,
`PoleItem` all share the same `(itemid)` signature in
`lwcommandport/layout/__init__.py`). When given a name string these
commands can't parse as a numeric ID, they silently coerce the argument
to `0` - a bogus/no-op ID - rather than erroring, resolving by name, or
opening a dialog. `SelectItem` is the one exception: its own Cmd
History entries (`SelectItem 10000003` for a name-based call) prove its
command handler really does resolve names to IDs internally, unlike
this family. This inconsistency across LightWave's native commands
appears to be a real, longstanding NewTek API quirk, not something
introduced by this connector.

The IDs are sequential per item, assigned in creation order starting
at `10000000` for the Object category in this scene: `ParentTest` was
the first Null created this session and got `10000000`; `ParentTest2`
(the 3rd Null created) got `10000002`; `ChildTest2` (4th) got
`10000003`.

**Getting the numeric ID from Python:** the missing piece had been
sitting unused in this project since early on. `_mcp_diag_response.json`
- the output of `lw_mcp_ring.py`'s `_introspect()` diagnostic from a
much earlier session - lists module-level `lwsdk` helper functions
never connected to this problem until now: `find_scene_item_by_name`,
`itemid_to_str`, `str_to_itemid`. `_find_item(name)` (already existing
in `lw_mcp_ring.py`, used by every read query) already returns the
opaque `NodeID` handle for a name; `lwsdk.itemid_to_str()` converts
that handle into exactly the numeric string Cmd History showed
(confirmed live: `lw_get_item_id("ParentTest3")` returned `"10000004"`,
matching the expected sequential position for the 5th Null created).

**Fix, confirmed live end-to-end:** added a `get_item_id` query to
`lw_mcp_ring.py` (wraps `_find_item` + `itemid_to_str`), exposed as
`lw_get_item_id(name)` in `server.py`, plus `lw_set_parent(child,
parent)` wrapping the full corrected sequence (resolve parent's numeric
ID via the read path, `SelectItem(child)` by name since that's proven
to work, `ParentItem(id)`). Tested against a completely fresh,
untouched pair (`ParentTest3`/`ChildTest3`) specifically to avoid
repeating mistake #4 above - `lw_get_hierarchy` afterward correctly
showed `{"name": "ChildTest3", "parent": "ParentTest3", ...}`.

**Not yet wrapped in their own tools, but fixed by the same mechanism:**
`TargetItem`, `GoalItem`, `PoleItem` share the identical root cause and
argument convention. `lw_get_item_id` already produces the correct
argument for any of them via `lw_run_command` (e.g. `lw_run_command
"TargetItem" [lw_get_item_id result]`); a dedicated wrapper analogous
to `lw_set_parent` is a quick follow-up if IK rigging through this
connector is ever needed, not attempted this session since it wasn't
the reported gap.

## Second finding: SelectItem(name) isn't reliable for Camera/Light either (follow-up session)

Wrapped `TargetItem`/`GoalItem`/`PoleItem` as `lw_set_target`/
`lw_set_goal`/`lw_set_pole`, reusing `lw_set_parent`'s shape (resolve
the reference's numeric ID, `SelectItem(item)` by name, send
`command(id)`). Live-tested `lw_set_target(item="Camera",
target="ChildTest")` against real LightWave - it silently applied the
target to `ChildTest3` (an unrelated Null that happened to be the
already-current Object) instead of Camera. Confirmed via
`lw_get_selection` this wasn't a timing issue (waited, re-checked,
`SelectItem("Camera")` provably changed nothing observable).

Root cause, again found via Cmd History (select Camera in Layout,
Motion Options, set Target Item to ChildTest manually):

```
EditCameras 30000000
SelectItem 30000000
MotionOptions
TargetItem 10000001
```

The real working sequence selects the Camera by its own **numeric ID**
(`30000000`), not by name. So `SelectItem(name)`'s internal name
resolution - which does work reliably for Objects (confirmed
repeatedly, e.g. `SelectItem ChildTest2` logged as `SelectItem
10000003`) - is not reliable for Camera/Light. This also revealed each
item-type category has its own numeric ID range: Objects start at
`10000000`, Lights at `20000000`, Cameras at `30000000` (confirmed:
`lw_get_item_id("Camera")` returned `"30000000"`, `lw_get_item_id`
against the scene's one Light returned `"20000000"`).

**Fix:** `_set_reference_item()` in `server.py` now resolves BOTH the
`item` and the `reference` to numeric IDs before sending anything -
`SelectItem(item_id)`, not `SelectItem(item_name)`. Never rely on
SelectItem's name resolution for this command family again, even
though it happens to work for Objects; resolving both sides uniformly
is simpler than tracking which categories are "safe" by name.
Confirmed live after the fix: `lw_set_target("Camera", "ChildTest")`
correctly showed `Camera.target: "ChildTest"` via `lw_get_hierarchy`,
and `lw_set_target("Light", "ParentTest4")` correctly showed
`Light.target: "ParentTest4"`. Re-verified `lw_set_parent` still works
after the change (no regression) on a fresh pair, `ParentTest4`/
`ChildTest4`.

Process note: this fix needed two Claude Desktop restarts to verify -
the first restart left a stale `server.py` process still running
(confirmed via `tasklist`/`Get-CimInstance Win32_Process`, two
processes with the same command line, one clearly older), meaning the
live connection may have still been talking to the pre-fix code. A
fully-quit-and-reopened restart (both processes freshly spawned
seconds apart) was needed before the new tool definitions actually
took effect. Worth checking process list rather than assuming a
restart worked if a just-fixed tool still shows the old behavior.

## lw_set_goal/lw_set_pole live verification (closing the last untested tool)

Expected this to need setting up a real IK chain (bones, or at least a
proper Full-Body IK setup) to test meaningfully. Turned out not to:
`goal()`/`pole()` are generic per-item properties in the SDK -
`lw_get_hierarchy` has queried them for every item type since
ROADMAP.md item 7, regardless of whether the item is actually part of
an active IK chain. So both were tested directly against a plain Null
already in the scene (`ChildTest3`, which by this point already had a
parent and a target set from earlier testing):

- `lw_set_goal("ChildTest3", "ParentTest2")` -> `lw_get_hierarchy`
  correctly showed `"goal": "ParentTest2"`.
- `lw_set_pole("ChildTest3", "ParentTest")` -> `lw_get_hierarchy`
  correctly showed `"pole": "ParentTest"`, alongside the still-correct
  `parent`/`target`/`goal` from earlier - all four relationship types
  set correctly on one item at once, a good comprehensive confirmation
  that the fix generalizes across the whole command family rather than
  being coincidentally right for `ParentItem`/`TargetItem` alone.

No further work needed here - all four `lw_set_*` tools are now fully
live-confirmed.

## Live playhead time query (ROADMAP.md item 9, the item 1 limitation carried since the start)

Goal: solve the oldest open limitation in this project - every
animatable read (`lw_get_camera_info`/`lw_get_light_info`/
`lw_get_transform`) has been hardcoded to `time=0.0` since item 1,
because there was no confirmed way to query LightWave's live playhead
position from Python.

**Root cause of why this looked unsolved:** it wasn't that the SDK
lacks the capability - the original `_introspect()` diagnostic (used
to find `LWCameraInfo`/`LWLightInfo` back in item 1) searched
`dir(lwsdk)` for a fixed list of substrings (`Channel`, `Surface`,
`Camera`, `Light`, `Item`, `Select`, `State`, `Transform`, `Scene`,
`Bound`) that simply never included anything time-related. Nobody had
looked. A widened probe (temporary `lw_probe_time`/`_probe_time`,
searching `Time`/`Frame`/`Current`/`Play`/`Clock`/`Tick`) found it
immediately:

- `lwsdk.LWTimeInfo()` - a plain-attribute class (`frame`, `time`) in
  exactly the same simple style as `LWSceneInfo`, already proven safe
  elsewhere in this connector. `.time` is the live playhead position in
  seconds - exactly the unit every animatable call already expected
  (they'd been passing a hardcoded `0.0` in that same unit).
- `lwsdk.LWInterfaceInfo()` also exposes `curTime` as a second
  candidate, not used since `LWTimeInfo` matched the codebase's
  existing pattern more directly.

**Fix:** added a `_current_time()` helper in `lw_mcp_ring.py`
(`lwsdk.LWTimeInfo().time`) and swapped the hardcoded `0.0` for it in
`_get_camera_info`/`_get_light_info`/`_get_transform`, each now also
reporting `evaluated_at_time` in its response instead of a static
"note" about the old limitation. Added a permanent `get_current_time`
query/`lw_get_current_time` tool (frame derived from
`time * LWSceneInfo().framesPerSecond`) so the evaluation time can be
checked directly without needing an animated item. Removed the
temporary `lw_probe_time` tool/`_probe_time` function once the fix
shipped, per this project's established pattern for diagnostic-only
code.

**Confirmed live with a real animated item**, not just trusting the
mechanism's plausibility from its method signature: created a fresh
Null (`TimeTest`), keyframed it at frame 0 (position 0,0,0 via
`lw_set_keyframe`) and frame 30 (position 10,10,10), moved the
playhead to frame 15 via `GoToFrame` (already proven-reachable), then:

- `lw_get_current_time` correctly returned `{"frame": 15.0, "time":
  0.5}` (30fps).
- `lw_get_transform("TimeTest")` correctly returned an interpolated
  position of ~(6.208, 6.208, 6.208) - not the frame-0 default of
  (0,0,0), and notably not a naive linear midpoint of 5.0 either. This
  matches LightWave's default TCB/spline easing curve shape: the
  original item-4 keyframe test (0→5 over the same 0→30 frame range)
  read back 3.104 at frame 15 - almost exactly half of 6.208, i.e. the
  same easing curve scaled 2x for this test's 0→10 range. That
  consistency is strong independent evidence the fix is evaluating at
  the correct time, not coincidentally producing a plausible-looking
  number.

**Process detour worth recording:** partway through verifying this,
`lw_ping` and writes both stopped working, and the Ring listener's
debug log showed it endlessly attach/detach-cycling without ever
receiving an event - exactly the signature of the already-documented
Master Plugin activation flakiness. Several remove/re-add cycles were
spent chasing that before checking the title bar and noticing it no
longer showed `(CP: 9735)` at all, and the Scene Editor had reset to
just the default `Light`/`Camera` - Layout itself had been restarted
at some point, and setup step 1 (enabling the Command Port itself) had
never been redone. Once that was fixed, the Ring listener worked
immediately. Lesson: if symptoms that look exactly like the known
Master Plugin flakiness persist past 2-3 retries, check the title bar
for `(CP: 9735)` and the scene contents (are previous session's test
items still there?) before assuming it's the same flaky-activation
issue again - it might be a full Layout restart instead, which needs
setup step 1 redone, not just step 2.

With this, every roadmap item is done except item 5 (Modeler reads),
which remains a documented, confirmed dead end.

## Multi-frame RenderScene progress tracking (STATUS.md item 1, closing the ROADMAP.md item 6 "untested" note)

Goal: verify whether `frame_count` correctly increments across a
multi-frame `lw_render_scene()` render, or jumps straight to done, or
stalls - flagged as untested since ROADMAP.md item 6 shipped. Involved
real environment trouble across several sessions (a full computer
restart mid-investigation, a stale two-python-process situation, and a
locked plug-in file) on top of the actual technical
questions - worth recording the process, not just the final answer.

**Setup friction before any real testing could start:** `FirstFrame(0)`/
`LastFrame(3)` (confirmed via `lwcommandport`, these are the real
Start/End Frame globals, not `GoToFrame` or the Preview range fields)
set the range correctly and were confirmed live via a screenshot of
Render Properties. But `lw_render_scene()` produced no observable
effect at all the first two attempts - traced to two different real
causes, not flakiness: (1) LightWave pops a blocking confirmation
dialog ("Do you want to set the render end frame to the slider end
frame (120)?") whenever `RenderScene` runs with `Range Type: Single`
and the configured End Frame differs from the timeline's end - a
one-way UDP command can't dismiss this, so the render never proceeds
until a human clicks it; (2) a second dialog ("Auto Frame Advance is
on. Turn off render display?") follows immediately after. Both need
"No" to proceed with the render display we want active.

**Root cause misdirected the first real investigation round:** with
those dialogs cleared, a render finished but `_mcp_render_status.json`
never updated - looked exactly like the Master Plugin activation
flakiness this project already has a documented fix for (remove/re-add
via Add Plugins, usually 1-3 tries). It wasn't. The Render Display
dropdown can keep showing "LW MCP Render Monitor" as a leftover UI
preference across a fresh Layout session even when the underlying
plug-in class was never reloaded - the debug log staying frozen for
days (`_mcp_render_debug.log`'s mtime) was the tell, not any error
message. Confirmed by explicitly switching the Render Display away and
back, which produced fresh log activity immediately.

**Once real data started coming in**, the actual technical question got
answered fast: `open()`/`close()` fire exactly once for the whole
`RenderScene` sequence (one open/close pair logged for a 4-frame
render), not once per frame as `lw_mcp_render_monitor.py`'s original
`frame_count` logic assumed (it incremented on `open()`). The real
per-frame signal, found by reading NewTek's own bundled sample plug-in
(`support/plugins/scripts/Python/Layout/FrameBuffer/framebuffer.py`,
which this project had not previously looked at for this file): a
`begin()` method, never overridden here, that the sample uses to reset
its scanline counter before each frame's `write()` calls.

**First fix attempt was incomplete, caught by testing rather than
assumed correct:** moved the increment to `begin()` and expected a
clean `frame_count` of 4 for a 4-frame render. Got 8. Checked Cmd
History's log of `pause()` calls (`'Alpha'`/`None` alternating,
matching `begin()`'s own call count exactly) and the Render Properties
Buffers tab: `Final_Render` and `Alpha` were both checked in the
"Render" column. Confirmed directly: `begin()` fires once per *enabled
render buffer* per frame, not once per frame alone - unchecking
`Alpha` (leaving only `Final_Render`) produced a clean sequence of
exactly 4 `begin()` calls, matching the 4-frame range exactly. A second
real bug surfaced in the same round: the plugin instance persists
across separate `lw_render_scene()` calls within one Layout session, so
`frame_count` was continuing to climb across renders (the immediately
following test read `12`, continuing from the prior render's `8`)
instead of resetting - fixed by resetting `self._frame_count = 0` in
`open()`, not just `__init__()`. Re-tested after both fixes: a fresh
4-frame render with only `Final_Render` enabled produced exactly
`frame_count: 4`, correctly reset from the previous session's `12`.

**Unplanned bonus finding, from reading Cmd History while debugging the
above:** `SetRenderDisplay` DOES take an argument over the network
(`SetRenderDisplay LW MCP Render Monitor`, confirmed via a real Cmd
History entry from manually switching displays) - contradicting this
project's own earlier documented conclusion (this file, "Render/camera
automation" section above) that there was no networked way to select
the active Render Display. The wrapped `lwcommandport` method was
simply generated without an argument (`def SetRenderDisplay(self):`),
the same class of bug as the `Ring()` fix in
`lwcommandport/__init__.py`. Fixed the same way. Also discovered: this
reload can get "locked" (Add Plugins reports it can't be added) if the
plug-in is currently the active Render Display - switching the display
away first, reloading, then switching back resolves it, an addition to
this project's list of known plug-in-reload quirks.

**Separately, environment trouble unrelated to the actual investigation:**
a full computer restart mid-session required redoing all three setup
steps from scratch (Command Port, Ring listener, render monitor) -
including hitting the exact "Plugins were not found or could not be
added" message for `lw_mcp_ring.py` despite it still showing (stale) in
the Master Plugins list from before the restart, resolved by the
existing uncheck/recheck toggle workaround, not a new issue. Two
`server.py` processes were also observed running simultaneously more
than once across this project's history (visible via
`Get-CimInstance Win32_Process -Filter "Name='python.exe'"`) - in this
session's case 3 days apart, clearly unrelated leftovers rather than
the same-session duplicate this project's memory previously flagged as
a concern; worth checking creation timestamps before assuming a stale
process is the cause of a given symptom.

## Bone chain traversal (STATUS.md item 2, closing item 7's deferred piece)

Goal: extend `lw_get_hierarchy` to walk bone chains within an object,
deferred since item 7 for lack of a real boned object to verify
traversal against. This project has a documented, real crash in an
adjacent SDK traversal area (`LWChannelInfo`/`nextGroup` - see
"LWChannelInfo crash" above), so this was approached deliberately step
by step rather than writing the obvious `while` loop and hoping.

**First surprise: no real mesh object was needed at all.** Before
reaching for Modeler to build a test object, checked whether `AddBone`
(a native Layout command, `lwcommandport/layout/__init__.py`) works on
a plain Null. It does: `AddBone("Bone1")` after selecting a fresh Null
(`BoneTestObject`) created a real bone, visible in Scene Editor nested
exactly like real parent/child items; `AddChildBone("Bone2")` added a
second bone chained under the first. This made the whole investigation
far cheaper than expected - no Modeler mesh-building detour, no
`.lwo` load, just two native Layout commands already in the wrapped
command list.

**Staged the actual traversal risk down before writing a real loop.**
Added a temporary, deliberately non-looping probe (`lw_probe_bones`/
`_probe_bones`, since removed) that checked, in order, each wrapped in
its own try/except:

1. Does `lwsdk.LWI_BONE` even exist (`hasattr(lwsdk, "LWI_BONE")`)?
   STATUS.md had flagged this as "the likely mechanism, unconfirmed."
2. Does a single `LWItemInfo().first(LWI_BONE, object_id)` call
   succeed, and is the result non-null?
3. Does a single `.next(first_bone_id)` call succeed, and is *that*
   non-null?

Ran this against the real 2-bone chain: all three came back clean -
`has_LWI_BONE: true`, `first_bone_name: "Bone1"`,
`second_bone_name: "Bone2"`, no exceptions, no crash. Checked Layout
was still fully responsive (`lw_ping`, `lw_get_scene_info`) before
proceeding - unlike `LWChannelInfo`/`nextGroup`, this API behaves like
the same safe `first()`/`next()` pattern already proven for
Object/Light/Camera iteration, not the one that crashed Layout
outright with no Python exception.

**Shipped the real traversal** in `lw_mcp_ring.py` (`_get_bones()`),
using the identical `while it != LWITEM_NULL` shape already proven for
the other item categories, plus a generous iteration cap
(`_MAX_BONES_PER_OBJECT = 200`) as an extra margin against a
hypothetical malformed/circular chain - not because anything suggested
one exists, but because a bounded loop costs nothing and this project
has exactly one precedent for an unbounded SDK traversal call going
wrong. Each bone reports the same name/parent/target/goal/pole shape as
every other item, attached to its host object's entry as a `bones`
list (only when non-empty).

**Confirmed live end to end:** `lw_get_hierarchy()` against the real
2-bone chain correctly returned `Bone1.parent == "BoneTestObject"`
(the host item) and `Bone2.parent == "Bone1"` - the actual chain
relationship, not just "a bone exists." No crash, no exception, on the
first real attempt at the full (bounded) loop - the staged probing
beforehand meant there was nothing left to discover by the time the
real loop got written.

Removed the temporary probe tool and function once this shipped, per
this project's established pattern (`lw_probe_channels`, `lw_probe_surf`,
`lw_probe_time` before it).

**Unrelated side investigation, same session:** the user asked whether
a different, newer LightWave-MCP project (Kartaverse's `lightwave-mcp`,
targeting LightWave 2025.0.3+, found locally as
`lightwave-mcp-master-2025`) had solved Modeler reads or had anything
else worth leveraging. It hadn't, on either count:

- No `LWComRing`/`IMaster`/`FrameBuffer` usage anywhere in the repo,
  and no companion `.py` file meant to be loaded inside LightWave via
  Add Plugins at all - it's a pure external client with connection
  management and command-cache introspection built around fire-and-
  forget `send_layout_command`/`send_modeler_command` calls, nothing
  more. It hasn't attempted what this project already solved for
  Layout reads, let alone Modeler.
- It still carries both bugs this project found and fixed independently:
  `Ring()`'s doubled-brace format-string bug (`"{{0}} {1}".format(...)`
  producing a literal `"{0} message"`), and `SetRenderDisplay(self)`
  taking zero arguments despite the native command accepting one. Both
  are apparently real, longstanding bugs in NewTek's own bundled SDK
  sample code, uncaught anywhere else and carried forward unfixed even
  in the current 2025 distribution.
- Modeler's command surface (`lwcommandport/modeler/__init__.py`) is
  byte-for-byte identical between the two forks - same 63 method names,
  zero additions in 6 years across a major version jump (2019.1.5 to
  2025.0.3). Real, independent evidence for item 5's Modeler-reads
  dead-end conclusion, not just this project's own testing.

No further work needed here - `lw_get_hierarchy` now covers item-level
parenting, IK relationships, AND bone chains, all live-verified.
STATUS.md's remaining-items list is down to one entry (Modeler reads,
confirmed dead end).

## Light/object visibility linking (ROADMAP2.md item 1)

Goal: wrap `IncludeObject`/`ExcludeObject`/`IncludeLight`/
`ExcludeLight` - found unused during the survey of
`lwcommandport/layout/__init__.py` that grounded `ROADMAP2.md`. All
four share the identical `(itemid)` docstring convention already known
to be unreliable for `ParentItem`/`TargetItem`/`GoalItem`/`PoleItem`
(see "ParentItem argument format" above) - name strings silently
no-op, and `SelectItem(name)` itself isn't reliable for Camera/Light
(see "Second finding"). Wrapped with the same `_set_reference_item`
helper unconditionally rather than testing whether the old assumption
would happen to hold here too.

Shipped `lw_include_light(light, obj)`, `lw_exclude_light(light, obj)`,
`lw_include_object_light(obj, light)`, `lw_exclude_object_light(obj,
light)`. Confirmed live end to end, via the actual UI panels rather
than just trusting Cmd History's logged IDs:

1. `lw_include_light("Light", "BoneTestObject")` -> Cmd History showed
   `SelectItem 20000000` / `IncludeObject 10000000` (correctly resolved
   IDs). Screenshot of Light Properties > Objects tab confirmed
   `BoneTestObject` listed with the "Exclude" checkbox unchecked - i.e.
   in Include mode, not just "some entry appeared."
2. `lw_exclude_object_light("BoneTestObject", "Light")` - the same
   relationship, set from the *other* item's side via the *other*
   native command (`ExcludeLight` instead of `ExcludeObject`).
   Confirmed two things at once: (a) toggling Include -> Exclude
   updates the same list entry's checkbox rather than creating a
   duplicate row, and (b) the relationship really is shared, bare data,
   not two independent lists that happened to look similar - after
   this call, BOTH the light's own Properties > Objects tab AND the
   object's own Item Properties > Lights tab (opened via the native
   `ItemProperties` command, initially thought not to exist based on a
   quick look but it does, under its own "Lights" tab) showed the
   "Exclude" checkbox checked for each other.

One incidental observation, not investigated further since nothing
broke: `ItemProperties` on a fresh Object (as opposed to a Null that
already existed in a scene from a `.lws` load) triggered `Cmd History`
entries for `ApplyServer PixelFilterHandler FiberFilter` and
`ApplyServer MasterHandler FiberFX`, and "FiberFX" appeared as a new
entry in the Master Plugins list - LightWave auto-registering a bundled
hair/fur rendering handler the first time an Object Properties panel
opens for real geometry, apparently unrelated to the light-linking
being tested. Layout remained fully responsive throughout (confirmed
via continued Cmd History activity and successful subsequent commands)
- worth knowing this happens, not treating it as a bug, but not chased
further since it didn't block anything.

No further work needed here - all four tools confirmed live and
symmetric. `ROADMAP2.md` item 1 is closed; item 2 (loading real
geometry via `LoadObject`) is next.

## Load real geometry into Layout (ROADMAP2.md item 2)

Goal: close the biggest capability gap identified in `ROADMAP2.md` -
this connector could create Nulls (`AddNull`) but had no way to bring
real mesh geometry into a Layout scene without a separate Modeler
round-trip. `LoadObject(filename)` was found unused during the same
command-list survey that grounded the whole of `ROADMAP2.md`.

Needed a real `.lwo` file to test against. Rather than build one via
Modeler (previously confirmed to have no simple scriptable primitive
command - see "ParentItem argument format"'s sibling investigations
and ROADMAP2.md item 2's own framing), checked the LightWave install
itself first: `support/genoma/rigs/` ships real `.lwo` rig-part files
as part of the bundled Genoma auto-rigging system. Picked the smallest
one available (`connector_01.lwo`, 622 bytes, under `Rig Parts/
01_Connectors/`) purely to keep the test object simple, not for any
functional reason.

Shipped `lw_load_object(filename)`, a thin wrapper around
`LoadObject` following the same one-way fire-and-forget pattern as
every other write in this connector. Confirmed live end to end, not
just that the command was sent:

- `lw_get_scene_info()` before: `["BoneTestObject", "Light", "Camera"]`.
  After `lw_load_object(<connector_01.lwo path>)`:
  `["BoneTestObject", "connector_01", "Light", "Camera"]` - the loaded
  object's name (derived from the file, not something we specified)
  appearing confirms LightWave actually parsed and loaded the file,
  not just accepted the command.
- `lw_get_transform("connector_01")` returned a valid position/
  rotation/scale, proving it's a real, queryable item like any other,
  not a broken reference.
- A screenshot showed real triangular mesh geometry in the viewport -
  visual, not just data-level, confirmation. Object Properties panel
  also independently confirmed "Objects in Scene: 2."

Not tested: relative paths, paths outside the LightWave process's
obvious reach (network shares, paths with unusual characters), or
loading multiple objects/layers via `LoadObjectLayer`. `filename` is
documented as needing to be an absolute path readable by the LightWave
process based on this one successful test, not verified against
failure modes.

No further work needed for the basic case - `lw_load_object` works.
`ROADMAP2.md` item 2 is closed; item 3 (scene file I/O) is next.

## Scene file I/O (ROADMAP2.md item 3)

Goal: wrap `SaveScene`/`LoadScene`/`ClearScene`/`SaveObject`, found
unused in the same command-list survey that grounded `ROADMAP2.md`.
`SaveScene()` takes no arguments (saves to the scene's already-known
filename), not useful for the unnamed scenes this project has always
tested against - used `SaveSceneAs(filename)` instead for the primary
save path.

**Save/clear/load round trip confirmed live, verified two ways, not
just "a file appeared":**

1. `lw_save_scene_as(<temp path>.lws)` against the live scene
   (`BoneTestObject`, `connector_01`, `Light`, `Camera`) - checked the
   saved file's actual content, not just its existence: it contained
   `AddNullObject 10000000 BoneTestObject` and `LoadObjectLayer 1
   10000001 <path>/connector_01.lwo`, the correct numeric IDs matching
   this project's established ID scheme (see PLAN.md "ParentItem
   argument format").
2. `lw_clear_scene()` -> `lw_get_scene_info()` correctly showed just
   `["Light", "Camera"]`.
3. `lw_load_scene(<same path>)` - popped a blocking "Change Content
   Directory?" dialog ("You are trying to load a scene which is not on
   the current content path") since the temp save path wasn't under
   LightWave's configured Content Directory. Answering "No" (don't
   change the content path) still let the scene load correctly -
   `lw_get_scene_info()` afterward showed `scene_name`/`filename`
   correctly reflecting the loaded file and all four items restored.

**`lw_save_object` surfaced a real, new problem, not just a rerun of
an already-solved one.** First attempt (`SelectItem(name)` then
`SaveObject(filename)`, the same shape as `lw_set_keyframe`) produced
LightWave's own error dialog: "Null objects are automatically saved
with the scene" - meaning `SaveObject` had fired against
`BoneTestObject` (a Null, still the "current object" from earlier
testing), not `connector_01`, even though `SelectItem("connector_01")`
had just been sent. `lw_get_selection()` confirmed it directly:
`connector_01: false`, `BoneTestObject: true`, unchanged.

Ruled out timing as the cause: repeated the `SelectItem`/
`lw_get_selection` pair as two fully separate tool calls (a real
network round trip apart, not two sends in one Python function) - no
change. Ruled out a naming mismatch: `lw_get_item_id("connector_01")`
resolved cleanly to `"10000001"` via this project's own read path,
proving the name is exactly right. Tried `SelectItem` with that
numeric ID directly (the fix already proven for Camera/Light/every
other item-relationship command in this project) - still no change.
This ruled out every previously-known failure mode for this command
family.

Reached for Cmd History again, the same tool that broke open the
original `ParentItem`/`SetRenderDisplay` investigations: asked the
user to manually click `connector_01` in Scene Editor. The log showed
**two** `SelectItem` calls for that one click:

```
SelectItem 40010000
SelectItem 10000001
```

`10000001` matches `lw_get_item_id`'s answer exactly - but `40010000`
is a new ID pattern never seen in this project before (Object/Light/
Camera IDs all start `1`/`2`/`3` followed by zeros; this starts `4`).
Sent both, in that order, via `lw_run_command` - `lw_get_selection()`
confirmed `connector_01` correctly became current. Tested whether the
`40010000` call was a one-time context-activation or needed every
time: switched to `BoneTestObject` via its own numeric ID (`10000000`,
confirmed working), then switched back to `connector_01` using its
plain numeric ID (`10000001`) **alone** - this time it worked. The
`40010000`-style call appears to be a one-time-per-object-per-session
activation, not a per-call requirement - once something (a manual
click, or replaying the two-ID sequence) has touched that object's
selection once, its regular numeric ID becomes reliable afterward.

**Deliberately did not bake a guessed formula into the shipped code.**
`40010000` invites a tempting pattern (`40000000 + object_index *
10000`, since `connector_01` was the 2nd object created, index 1) that
would predict this exact value - but that's one data point. Committing
an unverified numeric formula into a tool other work will depend on
risks a repeat of this project's `LWChannelInfo`/`nextGroup` lesson in
spirit if not in severity: confidently wrong code is worse than a
known gap. `lw_save_object` ships with the best *confirmed* fix
(resolve to the object's real numeric ID rather than trust
`SelectItem(name)`, consistent with every other tool in this
connector) and a clearly documented limitation for the untested case,
rather than a plausible-looking guess. With `SaveObject` finally
targeting the right item (once activated), the saved file was checked
byte-level, not just its existence: a real `FORM....LWO3TAGS` header
followed by real surface/tag data (`connector.lwo`, `CONNECTOR`,
`Generic_CreateConnector`) - a valid, non-corrupted LWO3 file.

**Follow-up worth doing, not attempted this session:** test the
`40000000 + index*10000` hypothesis against a second and third loaded
object to see if it actually holds, which would turn this from a
documented limitation into a real fix. Needs at least two more loaded
objects and the same Cmd History comparison method used here - not
attempted now for the same reason the formula wasn't shipped: one
successful guess is not confirmation.

`ROADMAP2.md` item 3 is closed for the confirmed cases; the
`lw_save_object` first-selection gotcha for freshly-loaded objects
remains open, documented rather than silently risking a wrong save.

## Camera property writes (ROADMAP2.md item 4)

Goal: wrap `ZoomFactor`/`LensFStop`/`ApertureHeight`/`ShutterOpen`/
`ShutterEfficiency`/`RollingShutter`, closing `lw_get_camera_info`'s
read-only status. Shipped `lw_set_camera`, bundling all six into one
call (`lw_set_keyframe`'s optional-params shape), using the numeric-ID
`SelectItem` fix already established for Camera/Light in "Second
finding." Also extended `_get_camera_info` to read back
`shutterOpen`/`shutterEfficiency`/`rollingShutter` (found on
`LWCameraInfo` in an earlier introspection dump but never previously
wired up) - needed a real way to verify the new writes rather than
trust a fire-and-forget send blind.

**`zoom_factor` and `aperture_height` confirmed live immediately** -
setting `aperture_height` alone (0.6) changed `focal_length_mm` from
41.25 to 1650.0 at the same `zoom_factor`, a real physical relationship
(film-back size vs. focal length), not a coincidence.

**`f_stop` silently no-op'd on the first attempt** - set to 2.8, but
`lw_get_camera_info` still read back the old 4.0. Not a repeat of any
previously-known failure mode (numeric ID was already correct, per the
fix above) - a new kind of problem: a real LightWave
precondition, not a connector bug. Confirmed by triggering the same
write via `lw_run_command` directly and asking the user to check for a
popup: "This option only applies when Depth of Field is turned on."
Sent the native `DepthOfField()` command once (no arguments - a
toggle, unlike most commands in this connector) and retried - `f_stop`
correctly read back as 2.8 afterward.

**The three shutter properties hit the identical pattern, one level
deeper.** All three silently no-op'd; the same error-dialog check
revealed "This option only applies when Particle Blur or Motion Blur is
turned on" (popped three times in a row for one `lw_set_camera` call
setting all three properties, confirming each is checked
independently). Sent `MotionBlur()` (same no-argument toggle shape as
`DepthOfField()`) expecting the same fix - it did not work. Retried
individually via `lw_run_command("ShutterOpen", [0.02])` and asked for
a screenshot to check: the same precondition error popped again, AND
the visible Camera Properties panel showed why - "Motion Blur" and
"Particle Blur" appear as **buttons** under a "Motion Effects" tab, not
checkboxes, strongly suggesting they open their own sub-panel/requester
rather than toggling a simple flag the way `DepthOfField()` evidently
does. `MotionBlur()` is very likely just the "open that panel" command,
not an enable/disable toggle - LightWave's own UI naming isn't a
reliable guide to a command's actual semantics, apparently even
between two features (DOF vs. Motion Blur) that look identically
structured in the Properties panel.

**Not solved this session:** how to enable Motion Blur (or Particle
Blur) via automation. Didn't chase this further given the escalating
guess-and-check cost already spent on `MotionBlur()` alone - shipped
`shutter_open`/`shutter_efficiency`/`rolling_shutter` in `lw_set_camera`
anyway, since the underlying write commands are correct and will work
the moment a human enables Motion Blur through the UI once; documented
the precondition clearly rather than silently shipping a tool that
looks like it works but doesn't, or spending more time chasing a fix
this session didn't clearly need.

`ROADMAP2.md` item 4 is closed for the confirmed cases (`zoom_factor`,
`f_stop`, `aperture_height`); enabling Motion Blur/Particle Blur via
automation remains open, a candidate for its own future investigation
if shutter-timing control specifically becomes needed.

**Resolved in the item 5 session.** The "Motion Blur is a button, not a
toggle" read above was a reasonable guess from the UI alone but turned
out to be wrong about the root cause. Working on item 5's light
toggles surfaced the same shape of bug three more times in the
`lwcommandport` stub (see "Light property writes" below), which
prompted a closer look at `MotionBlur`'s actual wrapped definition
rather than trusting the UI's button-vs-checkbox appearance: it was
`def MotionBlur(self): self._send_command("MotionBlur")` - wrapped with
**no way to pass an argument at all**, identical to the earlier
`Ring()`/`SetRenderDisplay()` bugs from ROADMAP.md. A stray "MotionBlur
1" spotted in Cmd History (logged from an unrelated manual UI click)
confirmed the real native command takes an enable/disable argument.
Fixed by adding `*args` to the stub, same pattern as the other two
fixes. Confirmed live: `lw_run_command("MotionBlur", [1])` now
correctly satisfies the precondition, and all three shutter properties
immediately read back the values that had been silently accepted (but
blocked from view) all along. The "button opens a sub-panel" UI
behavior is real and still true - clicking "Motion Blur" in the UI does
open a sub-panel - but that's a separate, cosmetic fact from whether
the *native command* takes an argument; it does. Lesson carried
forward into item 5: don't infer a command's real signature from how
its UI control looks (button vs. checkbox), only from the stub's actual
wrapped signature and Cmd History ground truth.

## Light property writes (ROADMAP2.md item 5)

Goal: wrap `LightIntensity`/`LightColor`/`LightFalloffType`/
`LightConeAngle`/`LightVisibleToCamera`/`LightCastsShadows`, closing
`lw_get_light_info`'s read-only status the same way item 4 closed it
for cameras. Shipped `lw_set_light`, bundling the first four into one
call, same shape and numeric-ID `SelectItem` pattern as `lw_set_camera`.

**`intensity` and `color` confirmed live immediately** - no
preconditions, no surprises, matching `zoom_factor`/`aperture_height`
from item 4.

**`LightFalloffType` duplicate-definition bug, found by reading code,
not live testing.** While wiring up `falloff_type`, a grep through
`lwcommandport/layout/__init__.py` turned up `LightFalloffType`
defined twice:

```python
def LightFalloffType(self, *args):
    """ LightFalloffType(type) """
    if len(args) != 1:
        raise Exception(...)
    self._send_command("LightFalloffType", args)
def LightFalloffType(self):
    """ LightFalloffType() """
    self._send_command("LightFalloffType")
```

Classic "last definition wins" Python bug - the correct, argument-taking
version was completely shadowed and unreachable; any call to
`lw.LightFalloffType(2)` would have raised a `TypeError` before ever
reaching a real command. Fixed by deleting the second (bare) version.
Found by code inspection this time, not a live symptom - worth noting
since it means the project's "always verify live" norm doesn't replace
reading the code carefully too; this bug would have looked like a
runtime failure the moment anyone tried to actually use the write side.

**`falloff_type` write confirmed live via UI screenshot** - Light
Properties showed "Intensity Falloff: Inv Distance^2" immediately after
sending `falloff_type=2` to a Point light. Initially looked broken
because `lw_get_light_info`'s own read-back didn't change - traced this
to a separate, still-open bug in the read path (see below), not the
write, only by checking the actual UI panel instead of trusting the
read tool's output blindly. Also hit a real LightWave constraint while
testing: falloff doesn't apply to Distant lights at all - confirmed via
LightWave's own error dialog, "This option does not apply to the
current light type," when tried on a Distant light. Created a real
Point light (`AddPointLight`) to test falloff properly instead of
fighting the constraint.

**`falloff` read-back bug, still open.** `LWLightInfo.falloff(light_id)`
always returns the scene-default value regardless of what was just
written - confirmed by writing `falloff_type=2`, checking the UI (write
worked), then calling `lw_get_light_info` and seeing the old default.
Tried the same `(id, time)` two-argument shape every other animatable
field in `_get_light_info` uses, in case falloff is channel-driven like
they are - confirmed live after a Layout plugin reload that this does
**not** fix it either: the two-argument call doesn't raise, it just
returns the identical stale value, so there's nothing to branch on.
Reverted to the plain one-argument call and documented this as an open,
un-worked-around limitation in `lw_mcp_ring.py`'s `_get_light_info`
rather than shipping speculative two-argument code that provided no
actual benefit - matches this project's standing preference for a
documented gap over a guessed fix that doesn't demonstrably help.

**`LightVisibleToCamera`/`LightCastsShadows` - suspected bug, live
verification proved it wrong.** Given the `MotionBlur`/
`SetRenderDisplay`/`LightFalloffType` pattern (three real bugs already
found this phase, all "wrapped with no way to pass an argument"),
calling `lw_run_command("LightVisibleToCamera", [0])` and seeing
`"Layout.LightVisibleToCamera() takes 1 positional argument but 2 were
given"` looked like the same bug a fourth time. It isn't: that error
only proves our stub's *current* zero-arg signature rejects extra
arguments, which is true of literally any zero-arg method - it says
nothing about whether the *native* command underneath actually accepts
one. The three earlier bugs were only confirmed as bugs because Cmd
History showed a real manual UI action logging an argument (e.g.
"MotionBlur 1"); no such evidence existed yet for this pair.

Checked properly: had the "Visible to Camera" checkbox located (Light
Properties > Basic tab - initially not visible at all because it's
grayed out/disabled for Point lights, a real constraint discovered by
switching Light Type and finding it becomes clickable under Spot or
Distant only) and clicked live. Cmd History showed a bare
`LightVisibleToCamera` with no argument following. Same test for "Cast
Shadows" (Light Properties > Shadows tab) showed a bare
`LightCastsShadows`, also no argument. Both are real argument-less
toggles - the original docstring's claim before this investigation
turned out to be correct, and the stub needed no fix. This is exactly
the scenario the project's live-verification norm exists to prevent
getting wrong: pattern-matching from a wrapper-level error to "probably
the same bug" would have produced a confidently wrong fix (adding
`*args` to a command that never wanted one) had it not been checked
against real Cmd History ground truth first.

Since neither toggle can be set to a known state or read back,
`lw_set_light` deliberately does not wrap them - `lw_run_command` is
the right tool for these two, same as `DepthOfField()` for item 4's
`f_stop`.

`ROADMAP2.md` item 5 is closed. Combined with item 4, this closes the
biggest remaining "reads but can't write" gap in the connector for
Camera and Light items.

## Multi-item / bulk selection investigation (ROADMAP2.md item 6)

Goal: figure out whether `AddToSelection` (tested during earlier work
and appearing to do nothing observable) is fixable, since real
multi-select would let every write tool above batch across items
instead of looping one item at a time.

**Root cause of the original "does nothing" finding.** The earlier
check read selection state via `flags() & LWITEMF_SELECTED` - the same
API `lw_get_selection`'s own docstring already documents as unreliable
("returned the same value for every item"). It was never a real test of
`AddToSelection`, just a broken read making a working command look
broken. Confirmed by re-running with `LWItemInfo().selected()` (the
read `lw_get_selection` actually uses) instead.

**Re-tested live, properly this time.** Checked `lwcommandport`'s stub
first - `AddToSelection`/`RemoveFromSelection` were already correctly
wrapped with `*args` and a `(itemid,)` argument check, unlike the
`Ring`/`SetRenderDisplay`/`MotionBlur`/`LightFalloffType` bugs found
earlier this phase, so no stub fix was needed here. Sequence: found two
Objects already in the live test scene already showing a real baseline
of simultaneous selection across categories (`lw_get_selection` showed
an Object, a Light, AND the Camera all `selected: true` at once before
touching anything - LightWave apparently keeps one "current" selection
per item-type category, all of which can be true simultaneously - this
is not the same thing as multi-selecting two items of the SAME type).
Isolated a clean test: `SelectItem(BoneTestObject's id)` to reset the
Object category down to one, confirmed only that one was
`selected: true`, then `AddToSelection(second Object's id)`.
`lw_get_selection` correctly showed BOTH Objects as `selected: true`
simultaneously afterward, and a live Scene Editor screenshot confirmed
both rows were highlighted, not a read-side illusion. Tested
`RemoveFromSelection` the same way - correctly dropped one item back to
`selected: false` while leaving the other selected.

Shipped `lw_add_to_selection(item)`/`lw_remove_from_selection(item)`,
resolving name to numeric ID first (same pattern as every other
item-reference tool here) since `AddToSelection`/`RemoveFromSelection`
share the "wants a numeric ID" quirk with the rest of this command
family. Unlike `_set_reference_item`'s shape, no preceding `SelectItem`
call is needed - `AddToSelection`/`RemoveFromSelection` ARE the
selection-modifying commands themselves. Confirmed live end to end
after a Claude Desktop restart, by name (not raw ID, to prove the
resolver path): added `BoneTestObject` back into a two-item selection,
then removed it again, both correctly reflected in `lw_get_selection`.

**The real finding, and why this doesn't fully deliver on the item's
original hope.** Tested whether a write command would apply to the
whole selection once two items were multi-selected: sent
`AddPosition(1, 0, 0)` with both `BoneTestObject` and
`lightwavemcp_test_object_out` reading `selected: true`. Only
`lightwavemcp_test_object_out` (the one most recently touched, via
`AddToSelection`) actually moved - `lw_get_transform` on
`BoneTestObject` still showed `[0, 0, 0]` afterward. Multi-selection is
real and correctly tracked by `LWItemInfo().selected()`/the UI
highlight, but write commands sent over the one-way Command Port still
only affect a single "current item" pointer - the same concept
`_set_reference_item` already has to manage via `SelectItem` for
`lw_set_parent`/`lw_set_target`/etc. There is no discovered mechanism
in this connector's command set for a single write call to fan out
across an entire highlighted selection.

`ROADMAP2.md` item 6 is closed: `AddToSelection`/`RemoveFromSelection`
are confirmed real and shipped, but they solve "represent a
multi-item selection state," not "batch a write across multiple
items" - every write tool in this connector still needs its own
per-item loop.

## IK chain configuration writes (ROADMAP2.md item 7)

Goal: enable/disable "Full-Time IK" and related chain-level flags
(Motion Options > IK and Modifiers), the piece `lw_set_goal`/
`lw_set_pole` don't cover - those two assign which item is the
goal/pole, this is about the chain's own behavior around that
assignment.

**Surveyed the stub first, before touching the UI.** Grepped
`lwcommandport/layout/__init__.py` for IK-related commands:
`GoalStrength`/`GoalObjective`/`SoftIK`/`SoftIKDistanceType`/
`SoftIKMin`/`SoftIKMax`/`IKInitialState`/`IKInitialStateFrame`/
`IKFKBlending`/`UseIKChainVals` were all already correctly wrapped with
real `*args` and an argument-count check - no repeat of the
`Ring`/`SetRenderDisplay`/`MotionBlur`/`LightFalloffType` bug in this
command family. Five candidates were wrapped bare, no arguments at
all: `UnaffectedByIK`, `EnableIK`, `EnableDeformations`, `EnableMC`,
`FullTimeIK` - the same shape that's turned out to be a real bug three
times this phase and a real toggle twice. Only investigated the two
this item's own description actually named (`FullTimeIK`,
`UnaffectedByIK`) rather than chasing all five blind.

**Both confirmed live as real argument-less toggles, matching the
`LightVisibleToCamera` precedent, not the `MotionBlur` one.** Selected
a real bone (`Bone1`, part of an actual `BoneTestObject`/`Bone1`/`Bone2`
chain) and opened Motion Options > IK and Modifiers. Clicked
"Unaffected by IK of Descendants" - Cmd History logged a bare
`UnaffectedByIK`, no argument following. "Full-time IK" was initially
grayed out and unclickable - a real precondition, found by assigning a
Goal Object (`lightwavemcp_test_object_out`, via the Goal Object
dropdown) to the same bone, after which it became clickable AND was
already checked, auto-enabled as a side effect of the goal assignment
itself rather than requiring its own command (Cmd History showed only
`GoalItem 10000001`, no separate `FullTimeIK` entry, at that point).
Unchecked it manually - Cmd History logged a bare `FullTimeIK`, same
shape as `UnaffectedByIK`. Neither needed a stub fix.

**`GoalStrength`/`IKFKBlending` confirmed live too**, sent directly via
`lw_run_command` before writing any wrapper: `GoalStrength(0.5)` and
`IKFKBlending(0.3)` on the same bone immediately showed as "Goal
Strength: 0.5" and "IK/FK Blending: 30.0%" in Motion Options - the
same 0.0-1.0-fraction-displayed-as-percent convention already known
from `lw_set_camera`'s `shutter_efficiency`. Neither showed a
precondition - both were visible and settable before any Goal Object
was assigned, unlike `FullTimeIK`.

Shipped `lw_set_ik_options(item, goal_strength=, ik_fk_blending=)`
(bundled-optional-params shape, like `lw_set_camera`/`lw_set_light`)
and `lw_toggle_ik_flag(item, flag)` (flag is `"full_time_ik"` or
`"unaffected_by_ik"` - a small dispatch tool rather than two separate
one-line tools, since both share the identical
resolve-select-then-bare-call shape). `lw_toggle_ik_flag` flips rather
than sets, documented the same way `lw_set_light` documents
`LightVisibleToCamera`/`LightCastsShadows`: there's no way to read
either flag's current state back, so a caller can't know in advance
which direction a toggle will move it.

**The real discovery of this item: bones were completely unaddressable
by this connector, for any purpose, not just IK.** Tried testing the
new tools against `"Bone1"` by name first, the same way every other
tool here resolves names - `_resolve_item_id` failed with "item not
found: Bone1". Root cause: `_find_item` (used by `lw_get_item_id`, and
so by `_resolve_item_id`) only iterates `LWI_OBJECT`/`LWI_LIGHT`/
`LWI_CAMERA` - it has never walked `LWI_BONE`, which is a separate
traversal only `_get_bones` performs (see "Bone chain traversal"
above), and `_get_bones` itself never captured each bone's own item ID,
only its name/parent/goal/pole. This was a real, previously-unnoticed
gap: no tool in this entire connector could ever target a bone by
name, for reading OR writing, before this investigation - the earlier
bone work (ROADMAP.md item 11/STATUS.md item 2) only ever reported
bones as data, never let anything address one afterward.

Fixed two ways:
1. `_get_bones` now includes `"id": lwsdk.itemid_to_str(bone_id)` on
   every bone entry, the identical conversion `_get_item_id` already
   uses for Objects/Lights/Cameras - exposed automatically through
   `lw_get_hierarchy` since that's `_get_bones`'s only caller.
2. `_resolve_item_id` (server.py) now checks `name.isdigit()` first and
   passes a purely numeric string straight through as the ID, instead
   of always treating its argument as a name to look up. This is a
   general fix, not IK-specific - any tool built on `_resolve_item_id`
   can now be pointed at a raw numeric ID obtained some other way (like
   a bone's `id` from `lw_get_hierarchy`), not just a name `_find_item`
   can already see.

Confirmed live end to end, after a Claude Desktop restart (server.py)
and a Layout plugin reload (lw_mcp_ring.py): `lw_get_hierarchy` reported
`Bone1`'s id as `"40000000"` - matching, exactly, Cmd History's own log
of a real manual click on that same bone in the Scene Editor
(`"SelectItem 40000000"`), confirming bones live in their own ID range
distinct from Object/Light/Camera's 10000000/20000000/30000000 (and
`Bone2` reported as `"40010000"`). Re-ran both new tools against
`"40000000"` directly: `lw_set_ik_options(goal_strength=0.9)` showed
"Goal Strength: 0.9" in Motion Options, and `lw_toggle_ik_flag(flag=
"unaffected_by_ik")` correctly unchecked the box, both confirmed via
screenshot and matching Cmd History entries.

Note for a future session: `Bone2`'s ID is `"40010000"` - the EXACT
same value as the unexplained "differently-scoped" `SelectItem 40010000`
Cmd History showed during item 3's investigation (see "Scene file I/O"
above), which was left as a documented gap rather than a
guessed formula (`40000000 + index * 10000`, since `connector_01` was
the 2nd object loaded that session, index 1). Here, `Bone2` is also the
2nd bone in its chain (index 1), and also landed on `40010000` -
completely independent contexts (one-time object-selection activation
vs. a bone's permanent item ID) producing the identical number for
"index 1" is real, if still circumstantial, support for that formula
being a real general LightWave convention (some kind of
position-within-a-collection ID scheme), not coincidence. Still only
two data points from two different phenomena, not a confirmed formula
for item 3's original object-selection case specifically - worth the
two/three-more-loaded-objects test item 3 already proposed, now with
more reason to expect it'll hold. Not chased further this session
since it's new, separate scope from item 7.

`ROADMAP2.md` item 7 is closed.

## Surface/material writes (ROADMAP2.md item 8)

Goal: `lw_set_surface`, the write-side counterpart to
`lw_get_surface_info`. New territory going in: `SurfaceEditor`
in the command list just opens the UI panel, it takes no settable
arguments, so there is no native Command Port command for this at all -
the real path is `lwsdk.LWSurfaceFuncs()`'s setter methods, the same
class `lw_get_surface_info` already reads through. This would be the
first write in the whole connector to go through the read-path's Master
plugin (`LWComRing`) instead of the one-way Command Port, since that's
the only place `lwsdk`'s surface API is reachable from Python at all.

**Checked the real bound method names before writing anything against
them.** Added a temporary `lw_introspect` MCP tool (wired to the
pre-existing but unexposed `_introspect()` diagnostic already in
`lw_mcp_ring.py`) to dump `dir(lwsdk.LWSurfaceFuncs())` from a live
session, since this SDK's Python bindings have already been found to
diverge from the C docs more than once (`byName`/`getFlt` return plain
Python lists/floats, not C-style out-params). Confirmed live:
`LWSurfaceFuncs` exposes `setFlt`/`setColorVMap`/`setImg`/
`setMaterial`/`setInt`/`setShadingModel`/`setTex` as real bound methods,
not just a C-docs claim - `setFlt` (the counterpart to `getFlt`, already
used for every scalar `lw_get_surface_info` field, including the vec3
`SURF_COLR`) was the obvious target.

**Wire format**: since this is the first write to ever go through
`LWComRing`'s `Ring()` mechanism instead of a native Command Port
command, and a surface write needs a surface name plus a whole object
of properties (not just one string arg like every existing
`lw_mcp_ring.py` query), designed `arg` as `"<surface_name>|<json
object>"` - the surface name kept outside the JSON (so it can contain
spaces without escaping) using `"|"` as a separator, on the assumption
a real surface name won't contain one. Confirmed by reading
`lwcommandport`'s `_send_command` that `Ring()` sends its whole string
as one raw UDP payload with zero escaping (`args=None` means no further
`join()`/formatting happens), so a JSON blob survives intact over the
wire - but `decodeData(('s:256', ...))` caps the whole `"{MCP} ..."`
message around 256 bytes, fine for one or two properties at a time, a
real limit for many at once or a very long surface name.

**The first live test appeared to hang Layout forever - a serious,
carefully-handled scare.** Sent `diffuse=0.5` against a real surface
(`CONNECTOR`, on `connector_01`/`lightwavemcp_test_object_out`, a
loaded `.lwo`). `lw_set_surface` timed out. `_mcp_ring_debug.log` showed
the incoming `"set_surface CONNECTOR|{\"diffuse\": 0.5}"` request logged,
then nothing - no further line ever appeared for that call. This is the
exact same signature as this project's one previously confirmed crash
(`LWChannelInfo`/`nextGroup`, see "LWChannelInfo crash" above): a
message logged, then total silence. Treated it with the same gravity -
did not retry blindly, asked the user to check for a crash dialog
(none) and confirm Layout's own responsiveness (screenshot showed the
UI, menus, and Master Plugins panel all fully working). Sent `lw_ping`
immediately after: it succeeded, proving the read-path listener itself
was still alive and answering other calls. Retried `set_surface` once
more with a different value (`diffuse=0.6`) to check reproducibility -
same silent-forever signature, and `lw_ping` still recovered
immediately afterward both times.

Given this was reproducible, non-recoverable for that specific call,
but *not* a full app crash the way `LWChannelInfo` was, shipped
`_set_surface` as a permanently-disabled stub (matching
`_probe_channels`'s precedent from the original crash) rather than
guess at a workaround - an "edit-session bracket" or different
threading/marshaling approach was briefly considered but never
attempted, since `LWSurfaceFuncs`'s own method list showed no
`editBegin`/`editEnd`-style methods to base such a guess on, and this
project's norm is a documented gap over confidently wrong code.

**That diagnosis was wrong, caught before it was finalized - a real,
useful methodology lesson.** Before considering item 8 closed as a
partial dead end, wrote the smallest possible standalone reproduction
of the actual mechanism, rather than re-reading the same live symptom
and trusting the pattern-match to the known crash: a three-line Python
script testing `_TOPIC_RE` (the regex `ring_event` uses to split the
`"{MCP} ..."` topic from the rest of the message) against a real
`set_surface`-shaped string. The result was immediate and unambiguous:

```python
>>> re.match(r'^\{(.+)\}\s*(.*)$', '{MCP} set_surface CONNECTOR|{"diffuse": 0.5}').groups()
('MCP} set_surface CONNECTOR|{"diffuse": 0.5', '')
```

The original pattern's `(.+)` is GREEDY - it matches from the first `{`
all the way to the LAST `}` in the entire string, not the first one.
Every command before this item happened to have a payload with no
braces in it at all, so this bug was completely invisible until
`set_surface`'s JSON-encoded argument introduced a second `{`/`}` pair.
`topic` came out as literal garbage (`'MCP} set_surface CONNECTOR|
{"diffuse": 0.5'`, not `"MCP"`), so `ring_event`'s own `if topic !=
TOPIC: return` silently dropped the message before `_handle_query` -
let alone `setFlt()` - was ever reached. There was never a hang inside
`setFlt` to diagnose; the message never got that far, on *either*
attempt. Both "confirmations" of the hang were really just two
confirmations of the same transport bug.

Fixed by making the regex's first group non-greedy (`(.+?)`), confirmed
via the same standalone test that this parses correctly for both a
plain command (`{MCP} ping` -> `("MCP", "ping")`) and a
brace-containing one (`{MCP} set_surface ...` -> `("MCP", "set_surface
...")`). Reverted `_set_surface` fully back to its real
`setFlt`-calling implementation - no reason left to believe it was ever
broken. Reloaded the plugin and re-verified live from scratch, not just
trusting the fix on paper: `diffuse=0.5` alone first - Surface Editor
screenshot showed "Diffuse 50.0%", `lw_get_surface_info` read back
`0.5`. Then `color=[1,0,0]` + `glossiness=0.8` together in one call -
screenshot showed a red color swatch (255/0/0, "Glossiness
80.0%" visible though grayed out, a real precondition since Specular
was 0% - not a sign of a problem), both matching `lw_get_surface_info`'s
read-back exactly. `setFlt(surf, SURF_COLR, (r,g,b))` accepting a plain
3-tuple, symmetric with `getFlt`'s return shape, is now confirmed live,
not just assumed by analogy.

**The real, reusable lesson for this project's own methodology**: a
debug-log signature that looks exactly like a previously-confirmed
crash (message logged, then silence) does not by itself prove the same
failure mode recurred. The two situations can look identical from the
log's point of view while having completely different root causes -
here, a transport-level parsing bug that never reached the SDK call at
all, versus `LWChannelInfo`'s real, immediate native crash. The fix
that actually mattered was writing the smallest possible standalone
reproduction of the specific mechanism in question (a three-line regex
test) rather than re-testing the same live symptom again and trusting a
plausible-looking pattern-match to a known failure. Also: LightWave
scene state does not survive a full Layout close/reopen unless
explicitly reloaded - the test scene had to be reloaded via
`lw_load_scene` twice during this investigation after full restarts,
each time correctly restoring `CONNECTOR` to its original defaults,
which incidentally re-confirmed `lw_load_scene`/`lw_get_surface_info`
together rather than being purely incidental overhead.

`ROADMAP2.md` item 8 is closed. `lw_set_surface` ships fully functional;
`lw_introspect` (temporary) has been removed, its job done.

## Keyframe/envelope reading (ROADMAP2.md item 9)

Goal: `lw_get_channels`, closing the last real gap `lw_get_transform`'s
single-point-in-time evaluation always had - seeing the actual keyframe
structure of an item's channels (which frames have keys, what value,
what interpolation shape), not just a value sampled at the live
playhead. Deliberately last on this roadmap: this is `LWChannelInfo`-
adjacent territory, the exact SDK area with this project's one
confirmed real crash (`LWChannelInfo().nextGroup()`, see "LWChannelInfo
crash" above) - `_probe_channels` had been sitting as a permanently
disabled stub since ROADMAP.md item 1b, blocked "until NewTek's actual
SDK docs/header... can be consulted, or until someone finds a working
reference sample."

**A new lead, found by reviewing an unrelated introspection
dump.** The original crash passed an item's own `NodeID` (from
`LWItemInfo`, e.g. via `_find_item`) as `nextGroup`'s first argument -
this was always just "the only ID this connector had on hand," never
confirmed to be the *correct* ID type for that call. Item 7's IK
investigation had incidentally dumped `dir(lwsdk.LWItemInfo())` for an
unrelated reason and it included a `chanGroup` method, never tried
before. This was the concrete, specific, non-speculative reason to
revisit an area that had been correctly left alone for the rest of the
project up to this point.

**Staged the risk down exactly the way ROADMAP.md item 11's bone
traversal did, with explicit user approval at every step involving a
previously-untested call in this SDK area:**

1. **Read-only recon, zero SDK risk.** `LWItemInfo().chanGroup(item)` is
   a plain getter, already proven-safe-in-spirit (same class as
   `_get_transform`'s `param()`, `_get_hierarchy`'s `parent()`/
   `target()`/`goal()`/`pole()`). Called it and reported its `repr()`/
   `type()` without ever touching `LWChannelInfo`. Confirmed live:
   returns a `NodeID`-typed SWIG object - same *type* as an item's own
   ID, but a different underlying handle (different memory
   address), a real, distinct value worth trying.

2. **The single cautious call, explicitly approved first.** Asked the
   user directly: "this carries real risk of crashing Layout again... do
   you want me to attempt this?" Only proceeded after an explicit yes.
   Called `LWChannelInfo().nextGroup(chanGroup_result, None)` - logging
   immediately before and after, the same discipline the original crash
   investigation used, so a crash this time would leave the same kind of
   forensic evidence instead of a mysterious gap. Confirmed live: it
   returned a real result, no crash, `lw_ping` succeeded immediately
   after. The `chanGroup()` hypothesis was correct - the original crash
   really was just the wrong argument type, not a fundamentally broken
   API.

3. **One more simple getter, still no loop.** Tried `groupName()` on
   both the starting `chanGroup` and the `nextGroup` result. Confirmed
   live: real, meaningful names - the starting group was named
   `"BoneTestObject"` (the item's own name) and the `nextGroup` result
   was named `"Bone1"` (a child bone). This showed `nextGroup` walks to
   OTHER, related channel groups (e.g. a bone's own group), not
   something needed to reach an item's own channels.

4. **A safe, read-only `dir(lwsdk)` scan** (no live SDK calls, no
   item/channel touched) before designing anything further, to check
   whether a real keyframe-reading API even existed: confirmed live that
   `lwsdk.LWEnvelopeFuncs` exists, along with `LWKEY_TIME`/`LWKEY_VALUE`/
   `LWKEY_SHAPE`/`LWKEY_TAN_IN`/`LWKEY_TAN_OUT`/`LWKEY_TENSION`/
   `LWKEY_CONTINUITY`/`LWKEY_PARAM_0..3` and `LWENVTAG_KEYCOUNT`
   constants. Also dumped `dir(lwsdk.LWEnvelopeFuncs())` itself (still
   just Python introspection on a fresh object, zero risk) and found
   `nextKey`/`prevKey`/`keyGet`/`findKey` alongside the expected write-
   side methods (`createKey`/`keySet`/etc., not touched - out of scope
   for a read-only feature).

5. **The combined chain, explicitly approved given two still-untested
   calls (`nextChannel`, `nextKey`) in this same SDK area.** Asked
   directly before running it, since chaining untested calls together
   compounds the crash risk even though each followed the exact
   "start handle + `None` prev" shape already proven safe for
   `nextGroup`. Logged before/after every individual call, not just the
   whole function. Confirmed live: `nextChannel(chanGroup(item), None)`
   -> real channel named `"Position.X"`; `channelEnvelope()` -> real
   envelope; `nextKey(envelope, None)` -> real key. `keyGet(key, param)`
   (2 args) failed with a clean, catchable `"takes exactly 4 arguments
   (3 given)"` - not a crash, just a wrong call shape, fixed to
   `keyGet(envelope, key, param)`. Retried: `key_time`/`key_value`/
   `key_shape` all came back as `[1, value]` (a `[status, value]` pair,
   not a bare value).

6. **Clarified the group hierarchy before building the real loop.**
   The chain above went `chanGroup(item)` -> `nextGroup` -> `nextChannel`
   - i.e. it had been reading `"Bone1"`'s channels, not the item's own.
   Tested `nextChannel(chanGroup(item), None)` DIRECTLY, skipping
   `nextGroup` entirely: also returned `"Position.X"` - confirming
   `chanGroup(item)` is already the traversable group for the item's OWN
   channels, and `nextGroup` is for something else (sibling/related
   groups, e.g. bones) not needed for this feature at all. This
   simplified the real implementation to not need `nextGroup` in the
   final version.

7. **The remaining unknown: what does "no more results" look like?**
   Every test so far only ever asked for the *first* result
   (`prev=None`). Explicitly flagged this gap and asked before testing
   it. Confirmed live, with the user's go-ahead: a second call to
   `nextChannel(group, first_channel)` returned a real second channel
   (`"Position.Y"` - the pattern continues correctly, not a one-shot
   fluke), and a second call to `nextKey(envelope, first_key)` on a
   channel with only one implicit key returned Python `None` cleanly -
   not a crash, not `LWITEM_NULL`, not an exception. `None` is the
   reliable loop-termination sentinel for both.

**With every individual piece proven safe, built and shipped the real
feature**: `lw_get_channels(name)`, a bounded double loop (channels,
then keys per channel) capped the same way `_get_bones` is
(`_MAX_CHANNELS_PER_ITEM = 20`, `_MAX_KEYS_PER_CHANNEL = 500` - generous
safety margins, not expected to ever bind on real data) rather than an
unbounded `while True`. `time` is converted from raw seconds to a frame
number via `LWSceneInfo().framesPerSecond`, matching
`_get_current_time`'s existing convention; raw seconds is also
included. `shape` is left as the raw `LWKEY_SHAPE` integer - no
confirmed mapping to LightWave's own interpolation names (TCB/Linear/
Stepped/etc.) was established this session, and guessing at one would
repeat exactly the mistake this whole investigation was staged to
avoid.

**Confirmed live two ways.** A static, never-keyframed Null
(`BoneTestObject`) correctly showed all 9 channels (Position/Rotation/
Scale x/y/z) each with exactly one implicit key at frame 0, holding
LightWave's real defaults (Position 0.0, Rotation 0.0, Scale 1.0) - a
clean baseline case. Then created a fresh Null
(`KeyframeTestNull`) and keyframed it via `lw_set_keyframe` at frame 0
(position `[0,0,0]`) and frame 30 (position `[10,5,0]`, rotation/scale
untouched). `lw_get_channels` correctly showed the real multi-key data
for Position.X/Y/Z (three keys each: frame 0, frame 30, and a bonus
key - see below) - and surfaced a new, previously-
unobservable LightWave behavior in the process:

- (CORRECTED - see "Animation and motion, part 2": the frame-900 key was
  `lw_set_keyframe` passing 30 to `CreateKey`, which takes seconds. Not
  LightWave bookending the scene.) Every channel, including ones never
  explicitly touched, got an extra
  key at `frame 900` (30 seconds at this scene's 30fps) - the scene's
  configured end frame - holding whatever its last value was. This
  looks like LightWave automatically bookending any keyed item's
  channels at the scene's range boundary, presumably to stop animation
  from extrapolating unexpectedly past the keyed range.
- Rotation.H/P/B and Scale.X/Y/Z - never explicitly set to a different
  value in either `lw_set_keyframe` call - show only TWO keys (frame 0
  and the frame-900 bonus key), not three. `CreateKey` at frame 30
  appears to skip adding a real keyframe on a channel whose value hasn't
  actually changed since the previous key, rather than stamping a
  redundant one everywhere.

Neither of these was possible to observe before this tool existed -
`lw_get_transform` can only ever report a channel's evaluated value at
one instant, never whether a real key exists at a given frame or how
many there are.

`ROADMAP2.md` item 9 is closed - the last item on this roadmap. All
four temporary diagnostic tools built during the staged investigation
(`lw_probe_chan_group`, `lw_probe_next_group`, `lw_probe_envelope_api`,
`lw_probe_keyframes`) have been removed, their job done; the original
`_probe_channels` stub from ROADMAP.md item 1b is left in place as the
permanent historical record of the crash this whole investigation
finally explained.

## Content Directory management (ROADMAP3.md item 1)

Goal: figure out whether `ContentDirectory(dirname)` could close a real,
already-documented gap from `ROADMAP2.md` item 3 - loading a scene or
object from outside LightWave's configured Content Directory pops a
blocking "Change Content Directory?" dialog that a one-way command
can't dismiss, so far only worked around by asking a human to click
"No" every time.

Checked the stub first: `ContentDirectory(self, *args)` already takes a
real argument correctly (`dirname`), no repeat of the missing-`*args`
bug class found repeatedly in earlier roadmaps. Tested directly via
`lw_run_command` before writing any wrapper: sent
`ContentDirectory(C:\Users\<you>\AppData\Local\Temp)` (the exact
directory the test scene lives in, outside LightWave's default Content
Directory) - Cmd History logged it cleanly, no error, no dialog.

**Confirmed live that this fully closes the gap.** Reloaded
`lightwavemcp_test_scene.lws` from that same Temp path via
`lw_load_scene` immediately after setting the Content Directory - no
"Change Content Directory?" dialog appeared this time, the scene loaded
silently, and `lw_get_scene_info` confirmed every item
(`BoneTestObject`, `connector_01`, `KeyframeTestNull`, `Light`,
`Camera`) came back intact. This is a real fix, not just a
workaround: the previous approach needed a human present to click "No"
every single load; this needs one command sent once per session before
the first load from an unfamiliar path.

Shipped `lw_set_content_directory(path)`, a thin wrapper (following the
same shape as every other simple settable command here). Re-tested
through the actual wrapped tool (not just `lw_run_command`) after a
Claude Desktop restart - Cmd History showed the identical
`ContentDirectory C:\Users\<you>\AppData\Local\Temp` line, confirming
the wrapper introduces no bugs of its own.

Surveyed but did not wrap two related commands: `ContentTypeDirectory(
type, dirname)` sets a per-content-type sub-path (e.g. just Objects or
just Scenes), but its `type` argument's real accepted values were never
confirmed live - guessing at an enum here would repeat exactly the
mistake this project's methodology exists to avoid, given `type`-style
integer arguments have already turned out to need live UI confirmation
more than once (`LightFalloffType`, `channelType`). `CreateContentPath`
(argument: `pathtype`) and `RecentContentDirs` (argument-less) both look
like one-shot UI actions (creating the standard subfolder layout,
opening a recent-directories menu) rather than pure setters worth
automating - not investigated further.

`ROADMAP3.md` item 1 is closed.

## Node Editor / PrincipledBSDF nodes (ROADMAP3.md item 2)

Goal: read (and eventually write) LightWave's node-based shading
parameters, especially the Principled BSDF node (base color, roughness,
metallic, specular - the same physically-based shading model most
modern renderers converged on), given explicit user interest in this
specific node type. Prioritized ahead of several other roadmap items
per that request, despite real structural complexity making
"deliberately last" the initial instinct when this roadmap was drafted.

**Confirmed up front, before any code: no native Command Port command
exists for this at all.** A survey of `lwcommandport/layout/__init__.py`
turned up only `NodeDisplacement`/`NodeDisplacementOrder`/`NodeEdges` -
none of which touch the graph itself. This meant the SDK's node API,
reachable only through the read-path's `LWComRing` Master plugin
(`lw_mcp_ring.py`), was the only possible route - the same
architectural shift `ROADMAP2.md` item 8 required for flat surface
properties, one level deeper still.

**Staged the investigation exactly the way item 8 and item 9 both
did**, given this was new, unmapped SDK territory: dir()-only
introspection first (zero risk), then one live call at a time, asking
for explicit approval before every new untested call - nine steps in
total.

**Step 1 - safe `dir(lwsdk)` scan, no live calls.** Filtered for "node"/
"shader"/"bsdf"/"principl". Confirmed a real, substantial node API
exists in this build: `LWNodeFuncs`, `LWNodeEditorFuncs`,
`LWNodeInputFuncs`, `LWNodeOutputFuncs`, `LWNodeUtilityFuncs`,
`LWNodeDrawFuncs`, `LWNodeMenuFuncs`, plus `LWBSDFFuncs` specifically
(very promising-looking given the goal) and `SURF_BSDF_INPUT`/
`NOT_BSDF` constants. Also dumped `dir()` on a fresh instance of each of
the most promising classes (still zero risk - Python introspection on
freshly-constructed objects, nothing live touched). `LWBSDFFuncs`
turned out to be a real, but different, thing than hoped: its methods
(`createBxDF`, `addBSSRDF`, `BxDF_SampleF`, `resetBSDF`, etc.) are a
*shader-plugin-authoring* API - for building custom BSDF rendering math
inside a plugin, evaluated at render time - not a way to read an
existing node's UI-configured parameters. A real dead end for this
specific goal, spotted from the method names alone before wasting any
live-call budget on it.

**Step 2, EXPLICITLY APPROVED - the first live call.** Resolved a real
surface (`CONNECTOR`, from the loaded `.lwo`, already used in item 8)
and called `LWSurfaceFuncs().getNodeEditor(surf)` - seen in an earlier
introspection dump, never called. Confirmed live: returned a real
`NodeID`-typed handle, no crash, `lw_ping` recovered immediately after.

**Step 3, EXPLICITLY APPROVED - enumerate nodes.** Chained
`LWNodeEditorFuncs`'s `numberOfNodes`/`nodeByIndex` (a bounded-count
shape, not an open-ended `first`/`next` traversal - deliberately chosen
to avoid re-guessing at a termination sentinel in a brand new class when
a safer shape was available) with `LWNodeFuncs`'s `nodeName`/
`serverUserName` to identify each one. Confirmed live, and found a
real surprise: `CONNECTOR` (using the classic flat "Standard"
material panel, never manually node-edited) already had a real 3-node
graph - `"Surface"` (the graph's root/output), `"Input"`, and
`"Standard (1)"`. LightWave 2019's nodal architecture underlies *every*
surface, not just ones a human has opened in the Node Editor - the
classic property panels are a friendly facade over an always-present
implicit graph.

**User added a real Principled BSDF node via the UI** (Surface Editor >
Edit Node Graph > add node, connected to the Surface node) so there
would be a real node of the target type to test against. Re-running the
enumeration correctly showed a 4th node, `"Principled BSDF (1)"` /
server name `"Principled BSDF"` - confirming the exact string to match
on going forward.

**Step 4, EXPLICITLY APPROVED - read a node's inputs.** Used
`LWNodeInputFuncs`'s `numInputs`/`byIndex` (same bounded-count shape as
step 3, deliberately not its `first`/`next` pair) to enumerate the
Principled BSDF node's inputs. Confirmed live: correctly enumerated all
27 real parameter names (`"Color"`, `"Roughness"`, `"Specular"`,
`"Metallic"`, `"Clearcoat"`, etc.), an exact match to the Surface
Editor's visible panel. Tried `evaluate_scalar`/`evaluate_vector` per
input to get each one's actual value - both failed identically: `"takes
exactly 4 arguments (2 given)"`. Not a crash, a clean, catchable error -
these calls need two more arguments than `(self, input)`, almost
certainly a shading-context structure (something like a per-shading-
point ray/vertex state) this connector has no way to construct outside
an active render callback. A real, confirmed dead end for reading a
parameter's live value *this specific way*.

**Step 5, EXPLICITLY APPROVED - a different hypothesis.**
`LWSurfaceFuncs` has a `chanGrp()` method (seen in an earlier, unrelated
introspection dump, never called) - possibly analogous to
`LWItemInfo().chanGroup(item)` from `ROADMAP2.md` item 9's keyframe
work, which would mean node parameters are reachable through the
already fully-proven `LWChannelInfo`/`LWEnvelopeFuncs` machinery instead
of fighting `evaluate_scalar`'s unclear extra arguments. Confirmed live:
returned a real `NodeID`-typed handle, no crash.

**Step 6, EXPLICITLY APPROVED - the critical test, first attempt.** Fed
`chanGrp(surf)`'s result into `LWChannelInfo().nextChannel(group,
prev)`, the exact traversal shape item 9 already proved safe for item
transform channels. Result: zero channels, but *not* a crash -
`nextChannel` just returned `None` immediately. The hypothesis wasn't
wrong, just incomplete.

**Step 7, EXPLICITLY APPROVED - refining via `nextGroup`.** Recognized
the parallel to item 9 precisely: `chanGroup(item)` alone hadn't reached
a bone's own channels either, one `nextGroup()` hop was needed to reach
`"Bone1"`'s own sub-group. Applied the same idea here: walked
`nextGroup(chanGrp(surf), prev)` in a bounded loop. Confirmed live:
found exactly one sub-group, named `"Nodes"` - a container, not yet an
individual node's group (still no direct channels on it either).

**Step 8, EXPLICITLY APPROVED - one more level.** Used `"Nodes"` as the
new parent for a second bounded `nextGroup` walk. Confirmed live: found
exactly two sub-groups, named `"Standard (1)"` and `"Principled BSDF
(1)"` - the real per-node groups, matching the two shader nodes in the
graph exactly. Neither had a direct channel yet, though - the mystery
wasn't fully solved.

**The missing piece, found via the UI, not more guessing.** Asked the
user to right-click "Roughness" on the Principled BSDF node and add an
envelope to it (matching LightWave's own UI path for making any node
parameter animatable). Re-ran the group enumeration: `"Principled BSDF
(1)"`'s group now showed a real channel, `"Roughness"` - confirming the
missing link. A node parameter is only a real, `LWChannelInfo`-reachable
channel once a human (or a future write tool) has explicitly enveloped
it; an un-enveloped parameter simply has no channel at all, which is
why steps 6-8's groups all legitimately showed zero channels rather than
crashing - there was never anything broken, just nothing there yet.
LightWave's own Graph Editor channel browser confirmed the exact same
hierarchy independently: `Channels > Surfaces > connector_01 > CONNECTOR
> Nodes > Principled BSDF`, matching `chanGrp(surf) -> "Nodes" ->
"Principled BSDF (1)"` precisely.

**Step 9 - the full end-to-end read, no separate approval needed** (a
chain of calls already individually proven safe, not new territory):
`channelEnvelope()`/`nextKey()`/`keyGet()` on the now-real Roughness
channel - the identical mechanism `_get_channels` already uses for item
transforms. Confirmed live: correctly read back `{"value": 0.1, "frame":
0.0, ...}`, an exact match to the UI's "10.0%".

**Shipped three real tools**, consolidating the nine temporary
diagnostic probes built during this investigation into clean, permanent
code (all nine `lw_probe_*`/`_probe_*` functions removed, their job
done): `lw_get_surface_nodes(surface)` (list every node, using the
proven `getNodeEditor`/`numberOfNodes`/`nodeByIndex` shape),
`lw_get_node_inputs(surface, node)` (list a node's real parameter names,
using `numInputs`/`byIndex` - documents the `evaluate_scalar`/
`evaluate_vector` dead end plainly rather than silently returning
useless data), and `lw_get_node_channel(surface, node, channel)` (the
full `chanGrp -> nextGroup -> nextGroup -> nextChannel ->
channelEnvelope -> nextKey -> keyGet` chain). Re-tested all three live,
end to end, after the consolidation - all matched the values already
confirmed during the staged investigation, proving the cleanup
introduced no regressions.

**Confirmed limitation to carry forward**: only parameters with
an existing envelope are readable. This is real value (anyone who has
already set up keyframed shader parameters, e.g. an animated Roughness
sweep, can now read that data back), but it does not yet answer "what
is Metallic currently set to" for a never-touched, un-enveloped
parameter - that would need either solving `evaluate_scalar`'s real
argument shape (the shading-context structure it wants was never
identified this session) or some other still-unexplored read path.
Writing (creating a new envelope/key, or wiring up node connections) was
deliberately out of scope this pass, following the same "confirm read
before write" discipline `ROADMAP2.md` item 8 used for flat surface
properties.

`ROADMAP3.md` item 2 is closed for reading; writing and the
un-enveloped-value read gap remain open, natural candidates for a
future session.

## Per-object render-visibility flags (ROADMAP3.md item 5)

Goal: `UnseenByCamera`/`UnseenByRays`/`UnseenByAlphaChannel`/
`UnseenByRadiosity`/`UnaffectedByFog` - five commands found during the
`ROADMAP3.md` survey, all wrapped bare (no arguments) in the stub, the
same shape that's turned out to be a real bug four times
(`Ring`/`SetRenderDisplay`/`MotionBlur`/`LightFalloffType`) and a
real toggle four times (`LightVisibleToCamera`/`LightCastsShadows`/
`UnaffectedByIK`/`FullTimeIK`) across the first two roadmaps. Checked
live rather than assumed either way, per this project's established
rule for this exact shape.

**Found the real UI location first.** Selected `connector_01`, opened
Object Properties, found all five candidates under the "Render" tab -
four styled as buttons (`Unseen by Rays`/`Unseen by Camera`/`Unseen by
Radiosity`/`Unaffected by Fog`), the fifth (`Unseen by Alpha Channel`)
not present as its own button at all - only an "Alpha Channel" dropdown
currently showing "Use Surface Settings" was visible instead.

**The four buttons: confirmed real toggles, no stub bug.** Clicked
each one in turn, checking Cmd History after each: `UnseenByCamera`,
`UnseenByRays`, `UnseenByRadiosity`, `UnaffectedByFog` all logged bare,
no argument following, exactly matching the current stub. All four
buttons showed checked afterward. No fix needed - shipped
`lw_toggle_object_visibility(item, flag)` directly mirroring
`lw_toggle_ik_flag`'s shape (resolve item, `SelectItem`, call the bare
command) since there's no way to read any of these back to a known
state, same limitation as the Light/IK toggles before them.

**The fifth, `UnseenByAlphaChannel`, turned out to be something else
entirely.** Asked whether the "Alpha Channel" dropdown had an option
matching this name - it didn't directly, but had exactly two choices:
"Use Surface Settings" (the current default) and "Constant Value".
Selected "Constant Value" and checked Cmd History: it logged
`UnseenByAlphaChannel 1` - **with an argument**, unlike all four
siblings. This is a real, confirmed stub bug (the same missing-`*args`
class as `Ring`/`SetRenderDisplay`/`MotionBlur`), fixed by adding
`*args` to the stub. But it also revealed something more interesting:
this command isn't a boolean "unseen by alpha channel" flag at all
despite its name and despite sharing the exact bare-call shape of its
four true-toggle siblings - it's the underlying command for the Alpha
Channel dropdown itself, an enum. Switched the dropdown back to "Use
Surface Settings" and confirmed live: logged `UnseenByAlphaChannel 0`,
completing the mapping (`0` = Use Surface Settings, `1` = Constant
Value - the only two options this dropdown offered, no others were
available to test). Shipped as its own tool, `lw_set_alpha_channel_mode
(item, mode)`, rather than folding it into the boolean-toggle tool where
it would have been actively misleading - documented the two confirmed
values plainly and flagged that other LightWave versions' documentation
mentions additional modes (e.g. Shadow Density) never independently
confirmed in this install's dropdown, so passing an unconfirmed integer
is explicitly at the caller's own risk.

**A real UI freeze occurred during live testing of both new tools,
worth recording even though it was never root-caused.** After
calling `lw_toggle_object_visibility(item="connector_01",
flag="unseen_by_camera")` and `lw_set_alpha_channel_mode(item=
"connector_01", mode=1)` back to back through the actual wrapped tools
(both returned clean success, no errors), the Object Properties/Scene
Editor/Command History/Master Plugins floating windows all stopped
responding to mouse interaction (couldn't drag the Cmd History
scrollbar, couldn't click into other panels), while the main Layout
window's left-side menu remained clickable. Cmd History kept logging
newly-arriving commands correctly even during the freeze (confirmed via
`lw_toggle_object_visibility`/`lw_set_alpha_channel_mode` calls made
while investigating), showing the Command Port and its processing loop
were still alive - this was not the same failure mode as the
`LWChannelInfo`/`nextGroup` crash (no silence, no unresponsive process),
more narrowly a UI-interaction freeze. `lw_ping` initially still
succeeded, then subsequently `lw_get_scene_info` timed out as the
session degraded further. Not clearly attributable to either new
command specifically - both had already logged cleanly with zero errors
in Cmd History well before the freeze became apparent, and this was a
very long session with many restart/reload cycles by this point, a
plausible alternative explanation (cumulative resource pressure) that
was not and could not be ruled out. Recovered cleanly via a full
LightWave close/reopen and scene reload, with no corruption - Object
Properties for `connector_01` displayed normally afterward, all four
toggles correctly reset to their saved (unchecked) state, and both new
tools were still functioning correctly post-recovery. Recorded as an
operational note, not a confirmed root cause - if this recurs
under more controlled conditions in a future session, especially
isolated to one specific command, it deserves the same staged
investigation this project has given its two confirmed real crashes.

`ROADMAP3.md` item 5 is closed.

## Render Globals / GI / quality settings (ROADMAP3.md item 3)

Goal: `RenderThreads`/`RenderTileSize`/`RenderAlgorithm`/`RenderMode`/
`Antialiasing` family/`RadiosityInterpolation`/`ObjGIRadiosityTolerance`/
`ColorSpaceOutput` family - closing the biggest remaining "can trigger a
render but can't configure it" gap. Checked exact stub signatures first
(a now-routine step): `RenderThreads`/`RenderTileSize`/`RenderAlgorithm`/
`RenderMode`/`ObjGIRadiosityTolerance`/`RadiosityInterpolation`/
`Antialiasing`/`MinAntialiasing`/`MaxAntialiasing` were all already
correctly wrapped with real arguments; `EnableRadiosity0`/
`EnableRadiosity1`/`BakeRadiosityScene`/the `ColorSpaceOutput` family
were bare zero-arg candidates needing live verification, per this
project's now-established rule for that shape.

**Found the real UI locations first**, via Render Properties (Render
menu > Render Properties). The "Render" tab showed "Render Tile Size:
64" and "Automatic Multithreading" (checked, with "Multithreading
Limit: 12" grayed out) - direct, confident matches for `RenderTileSize`
and `RenderThreads`.

**`RenderTileSize(32)` confirmed live, zero precondition** - the field
updated 64 -> 32 immediately.

**`RenderThreads(4)` confirmed live, and better-behaved than expected**
- not only did "Multithreading Limit" update to "4 Threads", but
"Automatic Multithreading" auto-unchecked itself as a side effect, with
no separate precondition command needed at all - a cleaner result than
`lw_set_camera`'s Motion Blur precondition, which needed an explicit
`DepthOfField()`-style toggle sent first.

**The Global Illumination tab.** "Enable GI" (checked) and a "Type"
dropdown showing only "Monte Carlo" - clicking it revealed no second
option ("monte carlo is the only option, strangely"). Toggled "Enable
GI" on/off repeatedly while checking Cmd History: `EnableRadiosity0`
logged bare every single time, confirming a real argument-less
toggle, no stub bug. Clicking "Bake Scene" (under "Interpolated Cache")
required "Enable Caching" first, then triggered a real, visible render/
bake process (a "Render Status" progress window, "Preprocessing
Frame...") - confirming `BakeRadiosityScene` is a real one-shot
render-trigger action, not a persistent setting, the same category as
`MatchGoalOrientation`/`KeepGoalWithinReach` found (and deliberately
left unwrapped) during `ROADMAP2.md` item 7's bone work.

**`ObjGIRadiosityTolerance` - a real, unresolved precondition.**
"Angular Tolerance: 20.0°" under the "Interpolated" sub-section looked
like an exact match. Sent `ObjGIRadiosityTolerance(45)` directly - got a
real LightWave error dialog: "This option only applies when Global
Illumination Mode is set to Monte Carlo Interpolated." Tried satisfying
it: `RadiosityInterpolation(1)` correctly checked the "Interpolated"
checkbox (confirmed live via screenshot) - but resending
`ObjGIRadiosityTolerance(45)` produced the *exact same* precondition
error again, unchanged. The dropdown only ever offered "Monte
Carlo" as a `Type` choice in this install - no distinct "Monte Carlo
Interpolated" *mode* (as opposed to the "Interpolated" checkbox, which
is evidently a different, narrower thing) was ever reachable to select,
despite the error message referencing that exact name. Left as an
unresolved gap - shipped `lw_set_gi_radiosity_tolerance` anyway
since the argument itself is confirmed correct (the same call succeeded
without an argument-count error both times), following the same
"ship the legitimate write, document the precondition" call
`lw_set_camera` made for its Motion-Blur-gated shutter properties before
that gap was later closed.

**A new operational finding, not specific to this item.**
Tested all four new tools together via one parallel tool-call batch
(`lw_set_render_globals(threads=2, tile_size=16)`,
`lw_toggle_global_illumination()`, `lw_set_gi_interpolated(1)`,
`lw_set_gi_radiosity_tolerance(30)`) - all four returned clean "sent"
success responses with no errors. But Cmd History told a different
story: `RenderThreads 2` and `RenderTileSize 16` logged correctly,
`EnableRadiosity0` logged correctly, but `RadiosityInterpolation`
logged as `0` - the OPPOSITE of the `1` actually sent - and
`ObjGIRadiosityTolerance` never appeared in Cmd History at all, the
same silent-drop symptom seen once already earlier in this same
investigation (with a single, non-batched call). Immediately re-sent
just `lw_set_gi_interpolated(1)` alone, sequentially - it logged
correctly as `1` this time, and the "Interpolated" checkbox showed
checked, confirming the tool itself was never wrong. This points to a
real, if unsurprising in hindsight, characteristic of the Command
Port: it's plain UDP, with no delivery or ordering guarantee, and this
project's own tools already document every write as "one-way,
fire-and-forget... no confirmation LightWave accepted it" - but this is
the first time that abstract caveat manifested as a concretely
observed, reproducible symptom (a wrong value logged, not just a
missing one) rather than just a theoretical risk. Lesson for future
work: sending several related settings together, whether via one
`lw_run_command` sequence or several tool calls in one batch, should be
verified afterward via a screenshot or read rather than trusting a
clean batch of "sent" responses at face value - this project's own
"one-way" framing is not merely a formality.

`EnableRadiosity1` and the `RenderAlgorithm`/`RenderMode`/
`Antialiasing`/`ColorSpaceOutput` families were surveyed (stub
signatures checked, confirmed real-`*args` where applicable) but not
tested live or wrapped this pass - no confident UI correspondence was
found for most of them under the VPR renderer this install defaults to,
and the item's core stated goal (thread/tile/GI quality control) was
already substantially met by the four tools shipped. Left open for a
future pass rather than guessed at.

`ROADMAP3.md` item 3 is closed for the confirmed subset.

## Scene environment/atmosphere (ROADMAP3.md item 4)

Goal: `Backdrop`/`BackdropColor`/`GradientBackdrop`/`SkyColor`/
`SkySqueezeColor` and the `Fog` family - a coherent, entirely untouched
category for a scene's visual environment, separate from geometry and
animation. Checked exact stub signatures first, as usual: most of the
color/numeric commands were already correctly wrapped with real
arguments; `Backdrop`/`GradientBackdrop`/`EnableVolumetricLights`/
`EnableVolumetrics` were the bare zero-arg candidates needing live
verification.

**Found the real UI location via the left sidebar's "Backdrop ^F5"
link**, which opens an "Effects" panel with Backdrop/Compositing/Legacy
Volumetrics/Processing tabs. Opening it logged a bare `Backdrop` in Cmd
History immediately - confirming `Backdrop()` is a panel-opener command,
the same category as `SurfaceEditor`/`ItemProperties`, not a setting to
wrap.

**`GradientBackdrop` confirmed a real toggle** - unchecking the real
"Gradient Backdrop" checkbox logged it bare, and the Zenith/Sky/Ground/
Nadir Color fields correctly grayed out, confirming it gates them.

**`BackdropColor`/`SkyColor` confirmed live with real color swatches** -
`BackdropColor(1, 0, 0)` showed red (255/0/0); after
re-enabling Gradient Backdrop, `SkyColor(0, 1, 0)` showed
green. `ZenithColor`/`GroundColor`/`NadirColor` (same panel, identical
confirmed `(red, green, blue)` signature) were found in the stub but not
independently live-tested this pass, given how consistently this exact
command shape has already proven correct twice in the same panel.

**Fog turned out to live somewhere different than expected.** The
"Legacy Volumetrics" tab of the Effects panel turned out to be a
plugin-based add-on system (Ground Fog/HyperVoxels 3.0/PixieDust, added
via an "Add Legacy Volumetric" dropdown) - a different mechanism
entirely from the flat `FogType`/`FogColor`-style commands being
investigated. The real match was found instead under Render Properties'
"Volumetrics" tab (not "Legacy Volumetrics"), which has "Enable
Volumetrics", "Fog Type", "Min/Max Distance", "Min/Max Amount", and "Fog
Color" fields matching the survey's command list closely.

**`EnableVolumetrics` confirmed a real toggle with a real, important
precondition role.** Sent `FogType(1)`/`FogColor(0, 0, 1)` while
"Enable Volumetrics" was unchecked - both were accepted without error
and logged cleanly in Cmd History, but Fog Type stayed "Off" and Fog
Color stayed white, no visible change at all. Sent `EnableVolumetrics()`
- confirmed it checked the box. Resent `FogType(1)` alone - this time
the dropdown correctly showed "Linear" (confirmed by clicking that exact
entry and finding no new Cmd History line, meaning it was already
correctly set to that value, just not freshly redrawn until interacted
with). This is exactly the DOF/Motion Blur precondition shape from
earlier roadmaps, now confirmed for the entire Volumetrics/Fog panel as
a whole.

**`FogColor` alone never visibly updated, even after the precondition
was satisfied - a real, unresolved gap.** Resent `FogColor(0, 0, 1)`
after `EnableVolumetrics` was confirmed checked and `FogType` was
confirmed showing "Linear" - Cmd History logged it cleanly, but the Fog
Color swatch stayed white (255/255/255), never showing blue. This is
different from every other color command tested this session
(`BackdropColor`/`SkyColor` both updated correctly), and different from
`FogType`'s own initial staleness (which turned out to just need a UI
interaction to redraw, not a real failure). Ambiguous whether
this is a real no-op specific to `FogColor` or just a redraw quirk that
would resolve with more UI interaction - left as an explicitly
flagged unconfirmed gap in `lw_set_fog`'s docstring rather than either
overclaiming success or dropping the parameter entirely.

Shipped four tools consolidating these findings: `lw_set_backdrop`,
`lw_toggle_gradient_backdrop`, `lw_toggle_volumetrics`, `lw_set_fog`.
Re-verified `lw_set_backdrop(color=[0,0,1])` and
`lw_toggle_gradient_backdrop()` through the actual wrapped tools after a
Claude Desktop restart - both logged correctly and the Backdrop Color
swatch showed blue, confirming the wrappers introduce no bugs
of their own.

Per-light `LightVolumetricSamples`/`LightVolumetricIntensity` (natural
extensions to `lw_set_light`, given Light Properties already showed
"Volumetric Samples"/"Volumetric Intensity" fields in earlier
`ROADMAP2.md` item 5 screenshots) and `EnableVolumetricLights` were
surveyed and confirmed real signatures but not tested live or wrapped
this pass - deliberately left for a future session rather than further
extending an already-large item.

`ROADMAP3.md` item 4 is closed for backdrop and fog, with `FogColor`'s
gap documented rather than resolved.

## Deeper bone rigging (ROADMAP3.md item 6)

Goal: a scoped subset of the 40+ bone-specific commands found in the
original `ROADMAP3.md` survey - `ROADMAP2.md` item 7 already covered
chain-level IK flags and goal/pole assignment, but a real bone's own
rigging properties (strength, rest length, weight map, falloff, active
state, limited range) were untouched. Checked exact stub signatures
first: most were already correctly wrapped with real arguments;
`BoneActive`/`BoneStrengthMultiply`/`BoneWeightMapOnly`/
`BoneLimitedRange` were the bare zero-arg candidates needing live
verification.

**Finding the real UI location took a few tries.** Bone1's item-level
Motion Options only showed IK goal/pole/chain settings (already wrapped
in `ROADMAP2.md` item 7) - no bone-specific rigging fields at all. The
generic Modify tab (Translate/Rotate/Transform tools) didn't have them
either. The actual panel turned out to be reachable via the "Properties"
button in the bottom status bar while a bone is the current item, which
opens a "Bones for BoneTestObject" panel - a different,
bone-specific properties dialog from both Motion Options and Item
Properties.

**This panel has object-wide settings above per-bone settings**, both
in the same dialog: "Use Bones From Object", "Falloff Type", "Faster
Bones", "Limited Bones Number" apply to every bone on the object; below
a "Current Bone" selector, "Bone Type", "Bone Active", "Rest Position/
Rotation/Length", "Bone Weight Map", "Strength", "Limited Range" (Min/
Max), and the muscle/joint-compensation family apply only to whichever
bone is currently selected there. `BoneFalloffType` specifically targets
the OBJECT-WIDE dropdown, not a per-bone one - worth remembering since
its name alone doesn't signal that scope.

**`BoneActive` confirmed a real toggle, with a real, interesting
default.** Clicking the checkbox live logged `BoneActive` bare in Cmd
History - no stub bug. Also found: a real, already-existing bone
(`Bone1`, part of a real 2-bone chain used throughout this project's
bone work) had "Bone Active" UNCHECKED by default, confirming a bone
can exist, be parented, and participate in a hierarchy while still
being inactive - a real LightWave rigging concept, not a connector
artifact.

**`BoneStrength(0.5)` and `BoneRestLength(2)` confirmed live with zero
precondition** - "Strength" showed "50.0%", "Rest Length" showed "2m",
both immediately.

**`BoneWeightMapName("TestWeightMap")` sent successfully but couldn't
be visually confirmed** - logged cleanly in Cmd History, no error, but
"Bone Weight Map" stayed "(none)" in the dropdown. Not treated as a
failure: this project's bone test rig (`BoneTestObject`) is a plain Null
with `AddBone`/`AddChildBone`-attached bones, no real mesh geometry or
vertex maps at all - there was never a real weight map named
"TestWeightMap" for the dropdown to match against. Documented as
likely-correct-by-signature (matching the confirmed `(name)` argument
shape) rather than independently verified, given the test rig's
own limitation rather than claiming success or failure either way.

**`BoneLimitedRange` confirmed a real toggle that gates real
fields** - checking it live correctly ungrayed the "Min"/"Max" fields
underneath (previously grayed at their defaults, 0m/1m) - the same
DOF/Motion-Blur precondition shape from earlier roadmaps, now confirmed
for bones too.

**`BoneFalloffType(2)` confirmed live and object-wide** - the dropdown
at the top of the panel (shared across all bones on the object) changed
from "Inverse Distance ^16" to "Inverse Distance ^2", confirming both
that the write works and that it's object-scoped, not
per-bone, exactly as its position in the panel suggested.

Shipped `lw_set_bone` (bundling `BoneStrength`/`BoneRestLength`/
`BoneRestPosition`/`BoneRestRotation`/`BoneWeightMapName`/
`BoneFalloffType`/`BoneMinRange`/`BoneMaxRange`) and `lw_toggle_bone_flag`
(`BoneActive`/`BoneLimitedRange`), following the exact `lw_set_ik_options`
+ `lw_toggle_ik_flag` split precedent from `ROADMAP2.md` item 7 for the
same reason: some properties are real settable values, two are
argument-less toggles with no way to read a known state back.
`rest_position`/`rest_rotation`/`min_range`/`max_range` weren't
independently live-tested - shipped by pattern-confidence given the
identical confirmed `*args` shape already proven for their siblings in
the same panel. Re-verified `lw_set_bone(strength=0.8)` and
`lw_toggle_bone_flag(flag="limited_range")` through the actual wrapped
tools by numeric bone ID after a Claude Desktop restart - both correctly
updated the panel ("Strength: 80.0%", "Limited Range" unchecked),
confirming the wrappers and `_resolve_item_id`'s numeric-passthrough
(from `ROADMAP2.md` item 7) work correctly together for bones.

The muscle/joint-compensation family (`BoneJointComp*`/
`BoneMuscleFlex*`/`BoneTwist*`/`BoneBulge*`) and
`BoneWeightMapOnly`/`BoneStrengthMultiply` were surveyed (all visible in
the same panel) but deliberately not wrapped this pass - real
organic-deformation features, but ones that would benefit from a real
mesh with actual weight maps to test against meaningfully, rather than
this session's plain-Null test rig. Left for a future, dedicated
session.

`ROADMAP3.md` item 6 is closed for the scoped subset.

## Morph/Endomorph control (ROADMAP3.md item 7)

Goal: `MorphAmount(morph)`/`MorphTarget(itemid)` - the classic
object-to-object morph, assigning a whole other item's shape as a blend
target for the current object, distinct from vmap-based Endomorphs
baked into a single object's own geometry. Checked stub signatures
first as usual: both already correctly wrapped with real arguments, no
repeat of the missing-`*args` bug class.

**The UI hunt came up empty, twice, before the real technique paid
off.** First guess: a Motion Modifier, since Motion Options already had
an "Add Modifier" dropdown for other per-item behaviors (Follower,
Effector, etc., seen while confirming this) - opened it on `connector_01`
and scanned the full alphabetical list live; no "Morph" entry anywhere
in it. Second guess: an Object Properties tab, on the theory that
Endomorphs are usually reached through a Deform-style tab in other
LightWave versions - checked the actual tab set in this install
(Primitive/Render/Appearance/Lights/Global/FX/Instancer) and confirmed
no "Deform" tab exists at all. Also hit a real interruption during this
phase: LightWave itself was accidentally closed and had to be reopened
and the scene reloaded mid-investigation - re-verified `lw_ping`/
`lw_get_scene_info` before continuing, confirming the connector and
scene state were both intact afterward.

**Found it by sending the command directly and reading LightWave's own
error dialog** - the same technique that already worked for
`ObjGIRadiosityTolerance` (item 3) and the Fog/Volumetrics precondition
(item 4), now proving itself again as a reliable fallback whenever a
dedicated panel can't be found by browsing alone. `MorphAmount(0.5)`
alone popped: "This option only applies when the current object has a
morph target." This confirms both that the command is real and exactly
what precondition gates it, without ever needing to find where a
"morph target" would normally be assigned through the UI.

**Satisfied the precondition and confirmed end to end.** Sent
`MorphTarget("10000000")` (using `BoneTestObject`'s numeric ID as an
arbitrary real item to serve as the target) directly via `lw_run_command`
first, then resent `MorphAmount(0.5)` - no error dialog this time, both
commands logged cleanly in Cmd History. No visible geometry change was
possible to confirm further, since `BoneTestObject` is a plain Null
with no real mesh to blend toward - a limitation of the test rig, not
evidence either way about the command's correctness.

Shipped `lw_set_morph(item, target=, amount=)`, resolving `target` to a
numeric ID the same way `lw_set_goal`/`lw_set_parent` do (this command
family shares the identical "wants a numeric ID, not a name" quirk).
Re-verified through the actual wrapped tool by name (not raw
`lw_run_command`) after a Claude Desktop restart:
`lw_set_morph(item="connector_01", target="BoneTestObject", amount=0.7)`
correctly logged `SelectItem 10000001` / `MorphTarget 10000000` /
`MorphAmount 0.7`, no error, confirming the wrapper and its numeric-ID
resolution work correctly together.

`SaveEndomorph(name)`/`UseMorphedPositions()` were surveyed (real
`*args` signature confirmed for the former) but not tested live or
wrapped this pass - a real vmap-based Endomorph save/use workflow needs
actual mesh geometry with real vertex data to test meaningfully, which
this session's Null-based and simple-loaded-object test rigs don't
provide well. Left for a future, dedicated session with a richer test
object.

`ROADMAP3.md` item 7 is closed - the last item on this roadmap. All 7
items are now done.

## Follow-up sweep: closing the easy/moderate open items

After `ROADMAP3.md` was fully done, reviewed the accumulated list of
"surveyed but not independently tested" and "shipped by pattern-
confidence" items across all 7 items, roughly ordered by expected
effort, and worked through the easy tier live.

**Backdrop: `ZenithColor`/`GroundColor`/`NadirColor`.** Sent all three
together (Gradient Backdrop already enabled from earlier work) -
Zenith showed yellow (255/255/0), Ground showed magenta (255/0/255),
Nadir showed cyan (0/255/255), all exact matches, no reordering issues
this time despite being sent as one parallel batch (unlike item 3's
earlier finding - each targeted a different field, so even
had reordering occurred it couldn't have corrupted any single field's
final value the way `RadiosityInterpolation` was corrupted before).

**Bones: `BoneMinRange`/`BoneMaxRange`/`BoneRestPosition`/
`BoneRestRotation`.** Re-enabled Limited Range first (it had been left
toggled off at the end of item 6's original session).
`BoneMinRange(0.5)`/`BoneMaxRange(3)` showed "Min: 500mm"/"Max: 3m"
correctly. `BoneRestPosition`/`BoneRestRotation` produced a
useful UI discovery: they look like plain, inert-looking buttons in the
Bones panel, not value fields - but clicking either one opens a real
"Set Bone Rest Position"/"Set Bone Rest Rotation" requester,
pre-populated with whatever value is already set. Sent
`BoneRestPosition(1, 2, 3)` then clicked the button: the requester
showed X:1m, Y:2m, Z:3m exactly. Sent `BoneRestRotation(10, 20, 30)`
then clicked its button: Heading:10.0, Pitch:20.0, Bank:30.0, also
exact. This is a reusable technique for any other "button-style" field
in this SDK - the button isn't just an action trigger, it's a live
requester reflecting current state, giving a clean confirmation path
even when a field isn't a simple inline text box.

**`EnableVolumetricLights` - confirmed real, but with a real,
important methodology correction.** Sent the bare command three times
via `lw_run_command` with no arguments each time. Cmd History showed
`EnableVolumetricLights 0`, then `1`, then `0` - alternating, as if a
real toggle's resulting state were being appended as an argument. This
looked, at first glance, exactly like the `UnseenByAlphaChannel`
discovery from `ROADMAP3.md` item 5 (a command that looked like a
simple toggle but turned out to secretly take an argument). Rather
than assume this pattern repeated and start editing the stub, ran the
actual definitive test instead: sent `EnableVolumetricLights` WITH an
explicit argument (`[1]`) and confirmed it raised
`"Layout.EnableVolumetricLights() takes 1 positional argument but 2
were given"` - the same error shape a bare-only stub method
always produces when called with too many arguments. This proves the
wrapped method itself only accepts zero arguments, meaning none of the
three earlier bare calls could possibly have sent a real argument
either - the `0`/`1`/`0` suffixes in Cmd History must be a LightWave
display convention (echoing some toggle commands' resulting boolean
state into the log for human readability) rather than evidence of what
was actually transmitted over the wire.

This is a important, generalizable finding for this
project's whole toggle-verification methodology going forward: **a
numeric suffix appearing in Cmd History is not, by itself, reliable
proof that a command takes an argument.** Only some toggle-shaped
commands get this echo treatment (most confirmed toggles this project
has tested - `UnaffectedByIK`, `GradientBackdrop`, `EnableRadiosity0`,
`BoneActive`, etc. - have always logged completely bare, with nothing
after the command name at all), so this was the first time the
distinction actually mattered. The reliable, definitive test going
forward is: does passing an explicit argument to the wrapped stub raise
a Python arg-count `TypeError`? If yes, the stub (and, by inference,
the real command) is argument-less; if the extra argument is
silently accepted instead, that's the real signal a stub fix is needed
- not whatever Cmd History happens to display.

Also confirmed via the same technique: `BoneWeightMapOnly` and
`BoneStrengthMultiply` (bone rigging) are both real toggles.
`BoneWeightMapOnly` additionally popped a real LightWave error dialog,
"This option only applies when using a weight map" - a real
precondition, consistent with this test rig never having had a real
weight map assigned (matching `BoneWeightMapName`'s own earlier
unconfirmed-by-necessity finding).

**Per-light `LightVolumetricSamples`/`LightVolumetricIntensity`.**
Opened Light Properties for `Light`, confirmed "Volumetric Samples: 2"/
"Volumetric Intensity: 100.0%" already visible (gated by "Affect
Volumetrics", already checked). Sent `LightVolumetricSamples(8)`/
`LightVolumetricIntensity(0.5)` - showed "8"/"50.0%", both exact,
zero precondition beyond the checkbox already being on.

**Shipped all of the above as real tool updates**, not just new
findings: extended `lw_set_backdrop`'s docstring to drop the "not
independently tested" caveat for the three gradient colors; extended
`lw_set_bone`'s docstring the same way for rest position/rotation/min/
max range; added `"weight_map_only"`/`"strength_multiply"` as two more
`lw_toggle_bone_flag` flag options; added `volumetric_samples`/
`volumetric_intensity` parameters to `lw_set_light`; and added a new
tool, `lw_toggle_volumetric_lights`, wrapping `EnableVolumetricLights`
with its methodology finding documented directly in the tool's own
docstring so a future session doesn't have to rediscover it. Re-tested
`lw_toggle_volumetric_lights`, `lw_set_light(volumetric_samples=10)`,
and `lw_toggle_bone_flag(flag="strength_multiply")` through the actual
wrapped tools after a Claude Desktop restart - all three returned clean
success.

**`ContentTypeDirectory` (per-content-type sub-path).** Found the real
UI first: Preferences > Paths tab, a list of buttons - "Scenes",
"Hierarchies", "Objects", "Images", "Envelopes", "Motions", "Previews",
"Animations", "Surfaces", "Nodes", "Shaders", "Dynamics", "Rigs",
"Sounds", "Lights", "Radiosity", "Color Tables", "Image Cache", "Vert
Cache", "Grid Cache", "Output Directory", "Backup Directory" - each
presumably a `ContentTypeDirectory(type, dirname)` target. Tested the
most likely hypothesis directly rather than guessing an enum: `type` is
the literal panel label string. Sent
`ContentTypeDirectory("Objects", "C:\...\TestObjDir")` via
`lw_run_command` - Cmd History logged `ContentTypeDirectory Objects
C:\...\TestObjDir`, and a screenshot of the Paths tab showed the
"Objects" button's own label had changed to "TestObjDir". This was a
useful discovery beyond just confirming the argument shape:
these per-type buttons double as a *live display* of the current
sub-path, not fixed captions - the same "button is also a live state
readout" pattern already found for bone Rest Position/Rotation earlier
in this sweep, now confirmed a second time in an unrelated panel.
Reverted with `("Objects", "Objects")` and confirmed via screenshot the
label went back to "Objects" exactly.

Shipped as `lw_set_content_type_directory(content_type, dirname)`,
then re-verified through the actual wrapped tool after a Claude
Desktop restart (not just the raw `lw_run_command` probe): called it
with `("Objects", "ToolVerify")`, confirmed via Cmd History
(`ContentTypeDirectory Objects ToolVerify`, identical shape to the
already-visually-confirmed raw test) that the tool dispatches
correctly, then reverted to `("Objects", "Objects")` again to leave the
test rig clean. Only `"Objects"` was exercised end-to-end against a
real UI change; the other twenty-one type strings are inferred from
the panel's own visible labels and shipped with that caveat rather than
claimed as independently confirmed.

**`SaveEndomorph`/`UseMorphedPositions`.** Definitive arg-count test
confirmed `UseMorphedPositions` is a real argument-less toggle
(explicit-argument call raised the stub's own arg-count `TypeError`).
Hunting for its real UI checkbox took several rounds: a web search
surfaced "Use Morphed Positions" as a Bone Properties checkbox that
lets bone deformation apply after morphs instead of before - but this
turned out to be from LightWave 2025's own documentation
(docs.lightwave3d.com/2025/bone-properties.html), not necessarily
accurate for 2019.1.5. Checked the actual 2019.1.5 Bones panel via a
full-panel screenshot (every checkbox: Bone Active, Maya Style Joints,
Use Weight Map Only, Weight Normalization, Multiply Strength by Rest
Length, Limited Range, Joint Compensation, Joint Comp for Parent,
Muscle Flexing, Parental Muscle Flexing, Muscle Bulge, Parental Muscle
Bulge, Twist) - no "Use Morphed Positions" anywhere. Also checked
Motion Options, General Options, and Object Properties (no "Deform"
tab exists in this build - Object Properties just lists modifier
entries like Morphing/Bones/Subdivision) - still nothing. Concluded
this checkbox likely doesn't exist as such in 2019.1.5, or is gated
behind a state (a real Endomorph plus active bones) this Null-based
test rig can't produce, and shipped `lw_toggle_use_morphed_positions()`
as a confirmed-real bare toggle with that UI-location caveat spelled
out, rather than continuing to chase a moving target.

That same full-panel Bones screenshot incidentally resolved an earlier
open question from this sweep: `BoneStrengthMultiply` does map to
"Multiply Strength by Rest Length" (visibly checked after the toggle
had been flipped) - an earlier pass had left this as an unpinned
candidate because it "didn't visibly change" in a narrower screenshot;
this fuller one shows it did.

`SaveEndomorph(name)` was tested by sending it directly against
`BoneTestObject` - it immediately popped a real LightWave error
dialog: "Null objects are automatically saved with the scene."
`BoneTestObject` is a Null, so this is a real, confirmed
precondition (SaveEndomorph refuses Nulls outright), not a stub bug.
Shipped as `lw_save_endomorph(item, name)` with this precondition
documented, but the actual successful bake - a new named Endomorph
appearing with correct deformed positions on a real mesh - is left
unconfirmed for a future session with a real loaded mesh object that
has real point deformation (bones or Morph Mixer) applied to it.

**The bone muscle/joint-compensation family.** The stub revealed a
clean pattern before any live testing was needed: `BoneJointComp()`/
`BoneJointCompParent()`/`BoneMuscleFlex()`/`BoneMuscleFlexParent()`/
`BoneBulge()`/`BoneBulgeParent()`/`BoneTwist()` are all bare toggles,
each paired with an amount setter -
`BoneJointCompAmounts(self, parent)`/`BoneMuscleFlexAmounts(self,
parent)` bundle both sides into one call, while
`BoneBulgeAmount`/`BoneBulgeParentAmount`/`BoneTwistAmount` are each
independent single-argument setters. This exactly matched what the
Bones panel's "Bone Displacement"/"Parent Displacement" section (seen
in an earlier screenshot from the `UseMorphedPositions` search) already
showed: seven rows, each a percentage plus what looked like its own
toggle button.

Verified the whole family live in one pass: sent `BoneJointComp()`
then `BoneJointCompAmounts(0.3, 0.6)` - a screenshot confirmed "Joint
Compensation" checked and reading 30.0%, "Joint Comp for Parent"
reading 60.0% but still UNCHECKED (I never called
`BoneJointCompParent()`) - proving these two rows are
independent toggles, and that the Amounts command sets both numeric
fields regardless of either checkbox's state. Then sent `BoneTwist()`
alone: it immediately popped a real LightWave error dialog, "This
option does not apply to the current bone type" - a real
precondition, consistent with the "Twist" row already appearing grayed
out in every screenshot of this panel (this test rig's bones are
Z-axis type). Then sent `BoneMuscleFlex()`, `BoneMuscleFlexAmounts(0.4,
0.7)`, `BoneBulge()`, `BoneBulgeAmount(0.55)`, `BoneBulgeParent()`,
`BoneBulgeParentAmount(0.8)` together and checked the result: Bulge
behaved exactly like Joint Comp (both `bulge` and `bulge_parent`
showed checked, because I'd explicitly called both `BoneBulge()` AND
`BoneBulgeParent()` this time - not a contradiction, just the natural
result of toggling both), amounts read 55.0%/80.0% exactly. But Muscle
Flex showed a real asymmetry: both "Muscle Flexing" AND "Parental
Muscle Flexing" appeared checked despite only calling
`BoneMuscleFlex()` - never `BoneMuscleFlexParent()`. Suspecting a
misread, asked for a zoomed screenshot specifically of those two rows;
the user confirmed both were checked. This means
`BoneMuscleFlex()` controls both checkboxes together, unlike the
joint-comp/bulge pairs - documented as a real, confirmed asymmetry
rather than assumed to be identical to its siblings.

Shipped as seven new `lw_toggle_bone_flag` flags (`joint_comp`/
`joint_comp_parent`/`muscle_flex`/`muscle_flex_parent`/`bulge`/
`bulge_parent`/`twist`) plus a new `lw_set_bone_deform(item, ...)` tool
bundling the five amount setters with the same "send self/parent
together, defaulting the omitted one to 0.0" shape lw_set_camera-style
tools in this file already use for paired native commands.

Along the way, revisited `UseMorphedPositions` (shipped in the
previous item's follow-up pass with a "couldn't find its UI checkbox"
caveat) with the Bones-panel screenshots gathered during this same
investigation - and separately, the earlier restart-verification call
to `lw_toggle_use_morphed_positions()` had left an error dialog sitting
unseen on screen: "Use Morphed Positions not supported with the
current bone mode." This is close enough to the 2025 documentation's
"not supported with Limited Bones" that it upgrades the earlier
caveat - the feature and its precondition are both real in 2019.1.5,
just gated behind a bone mode this test rig doesn't have, not absent
from the UI as originally assumed. Updated that tool's docstring
accordingly.

**`EnableRadiosity1` - definitively resolved, a new category of
finding for this project.** Every prior "surveyed but not confirmed"
command in this project turned out to be either a real toggle, a
real stub bug (missing `*args`), or gated behind a real precondition.
This one is different: the definitive arg-count test first confirmed
it's a real bare command (passing an argument raised the stub's own
arg-count `TypeError`), but sending it bare produced LightWave's own
error dialog - not a precondition message, but "Unknown command:
'EnableRadiosity1'". LightWave's command parser itself doesn't
recognize this command name at all in 2019.1.5, despite
`lwcommandport`'s stub defining it correctly. The stub was very likely
generated against a different LightWave version whose command set
included this command and 2019.1.5's doesn't (or never did) - either
way, there's no real command underneath to wrap, so `lw_toggle_
global_illumination`'s docstring was updated to state this
conclusively rather than leaving it as an open "not confirmed" gap.

Remaining open items (moderate/hard tier: the
`ColorSpaceOutput`/`RenderAlgorithm`/`RenderMode`/`Antialiasing`
families, the `FogColor` and `ObjGIRadiosityTolerance` mode gaps, Node
Editor writing, and reading un-enveloped node parameters) are left for
a future session, roughly in the difficulty order already established.

## Node Editor writing (ROADMAP3.md item 2 follow-up)

After the moderate-tier sweep, reviewed `ROADMAP3.md`'s own "Remaining
work, ranked by usefulness" list and picked the top item: Node Editor
writing, the single biggest capability gap left in the connector
(reading node graphs worked, but nothing could create nodes, wire
connections, or write a parameter value).

**Staged this exactly like the original node-reading investigation**,
since it's the same unmapped SDK territory from a different angle:
dir()-only introspection first (zero risk), then progressively riskier
live calls, asking for explicit approval before each new category.

**Step 1 - safe dir() scan, no live calls.** Added a temporary
`lw_probe_node_write` tool that constructs fresh instances of every
node-related class the read-side investigation already found
(`LWNodeFuncs`/`LWNodeEditorFuncs`/`LWNodeInputFuncs`/
`LWNodeOutputFuncs`/`LWNodeUtilityFuncs`/`LWNodeDrawFuncs`/
`LWNodeMenuFuncs`) and filters their `dir()` output for write-
suggestive keywords (add/create/new/insert/remove/delete/connect/
disconnect/set/etc.). Confirmed live: a real, substantial write API
exists - `LWNodeEditorFuncs.addNode/connect/destroyNode/setXY/reset`,
`LWNodeFuncs.setNodeColor/setNodeColor3/setNodePreviewType`,
`LWNodeInputFuncs.create/createCustom/destroy/disconnect/
connectedOutput`, `LWNodeOutputFuncs.create/createCustom/destroy/
setValue`.

**Step 2, EXPLICITLY APPROVED - real argument counts via the zero-arg
TypeError technique.** Added `lw_probe_node_write_sigs`, which calls
each candidate with zero arguments and captures the resulting Python
`TypeError` - the same safe signature-discovery trick that already
worked for `evaluate_scalar`/`evaluate_vector` in the read
investigation (a bad argument count fails in Python before any native
LightWave call happens, so this cannot touch scene state). Confirmed
live, real argument counts for all twelve candidates (subtracting the
implicit `self`): `addNode` takes 2 args, `connect` takes 2,
`destroyNode`/`reset` take 1 each, `setXY` takes 3;
`setNodeColor`/`setNodePreviewType` take 2, `setNodeColor3` takes 4;
`LWNodeOutputFuncs.create` takes 3, `createCustom` takes 5, `setValue`
takes 2, `destroy` takes 1; `LWNodeInputFuncs.create` takes 5,
`createCustom` takes 6, `disconnect`/`connectedOutput`/`destroy` take
1 each.

**A real, important architectural finding from the argument-count
pattern alone, before any further live testing**: `setValue` exists
only on `LWNodeOutputFuncs`, with no matching method on
`LWNodeInputFuncs`. This strongly suggests the whole write API is
shaped for *authoring custom plugin node types* (a plugin computes a
result and pushes it via its own output's `setValue`) rather than for
*directly setting an existing built-in node's default input parameter*
like Roughness - echoing this project's earlier `LWBSDFFuncs` dead end
from the read investigation (a real API, but for plugin authors, not
for scripting an existing graph). This means the un-enveloped-
parameter-read gap this project already carries forward likely has no
write-side answer here either - `addNode`/`connect`/`destroyNode`/
`setXY` still look like real graph-editing operations worth
pursuing, just not a full solution to that specific older gap.

**Step 3, EXPLICITLY APPROVED - the first real scene-mutating test.**
Added `lw_probe_add_node(surface, node_type)`, calling
`LWNodeEditorFuncs().addNode(editor, node_type)` against a real
surface's node editor (the same `getNodeEditor()` call
`_get_surface_nodes` already uses). Confirmed live end to end:
`addNode(editor, "Principled BSDF")` against `CONNECTOR` succeeded,
returned a real `NodeID`-typed handle, and - confirmed via a user
screenshot of the actual Node Editor UI, not just a clean return value
- a new "Principled BSDF (1)" node appeared in the graph.
`node_type` is exactly the `server_user_name` string
`lw_get_surface_nodes` already reports (e.g. "Principled BSDF"), not
the instance-suffixed `node_name`. The new node is added disconnected
- it does not automatically wire into the Surface node's Material
input, confirmed by the same screenshot showing the surface still
rendering through "Standard (1)" only.

**Shipped `lw_add_node(surface, node_type)` as a permanent tool**,
consolidating the temporary `_probe_add_node` diagnostic into
permanent `_add_node` code in `lw_mcp_ring.py` (matching the project's
established practice from the read investigation of removing `probe_*`
scaffolding once a piece is solidly confirmed, rather than waiting for
the entire write investigation to finish before shipping anything).

**A real, serious finding immediately after shipping, found the hard
way rather than guessed at: an invalid `node_type` freezes Layout.**
Tried `lw_add_node("CONNECTOR", "Constant")` next, assuming "Constant"
(a category heading visible in the Node Editor's own "Add Node"
browser panel) would work the same way "Principled BSDF" had. Instead
of a clean error, LightWave popped a real, modal "Plug-in Missing: No
plug-in of type NodeHandler found with name Constant. Would you like
to load it from disk?" dialog - and because it's modal, it froze
Layout's entire main thread. The ring listener query timed out
immediately after, which at first looked like the Master Plugin
listener had silently deactivated again (a known flaky-activation
issue this project has documented before) - but a screenshot of the
actual frozen screen revealed the real cause: the dialog itself, not a
listener problem, and the Master Plugins list still showed the ring
listener correctly checked the whole time. The user reasonably
described this as Layout "crashing" - a indistinguishable
symptom from the outside (frozen, unresponsive, no visible cause) until
that screenshot revealed the actual blocking dialog underneath.
Dismissing it with "No" and restarting Layout/reloading plugins/
restarting Claude Desktop fully recovered the session with zero
corruption - confirmed via `lw_ping` succeeding again immediately
after. This is the exact same failure shape as the Content Directory
dialog from `ROADMAP2.md` item 3: a blocking dialog a
one-way, fire-and-forget command has no way to dismiss on its own.

**Lesson, now baked into `lw_add_node`'s own docstring as a CRITICAL
warning**: `node_type` must only ever be an exact `server_user_name`
string already confirmed to exist via `lw_get_surface_nodes` on a real
node instance already present in a graph (e.g. "Principled BSDF",
"Standard") - never a category name from the Node Editor's own browser
UI, and never a guess, against a live, unattended session. The
earlier, pre-incident version of this docstring had actually listed
"Constant" as a plausible example value alongside "Principled BSDF"/
"Standard" - purely an inference from the Node Editor's category list,
never itself live-tested before being written down. That's a real
methodology lesson for this specific investigation: this project's
core discipline is "verify live before documenting as confirmed," and
this slipped through only because it was offered as an *illustrative
example* rather than a *specific confirmed claim* - worth remembering
that even documentation-adjacent examples deserve the same live-first
scrutiny as a stated fact, not just headline claims.

**Remaining for a future session**: `connect(output, input)` (wiring
one node's output socket to another node's input socket - the 2
required arguments are presumably output/input handles, not node
handles directly, meaning enumerating a node's OUTPUT sockets by name
- the `LWNodeOutputFuncs` equivalent of `LWNodeInputFuncs.numInputs/
byIndex` - is an open sub-question not yet answered), `destroyNode`
(remove a node - 1 arg, presumably just the node handle, no editor
context needed), and `setXY` (reposition a node in the graph view - 3
args, presumably node/x/y). `lw_probe_node_write`/`lw_probe_node_write_sigs`
are left in place as reusable diagnostic tools for that follow-up work
rather than removed, since the investigation is unfinished,
unlike `_probe_add_node` which is now fully superseded by the
permanent tool.

### Step 2: `connect` - works, then freezes Layout (tool pulled)

Output-socket enumeration, the open sub-question above, was answered
with two read-only probes before any connect call:

- `LWNodeOutputFuncs` exposes `first`/`next`/`byIndex`/`numInputs`
  (apparently the output count despite the name)/`name`/`type`/`node`.
  On a Principled BSDF, `numInputs` reports 1 output, but
  `byIndex(node, 0)` returns no handle; `first(node)` returns it
  (named "Material"). Use `first`/`next` for outputs.
- `LWNodeEditorFuncs.getRootNodeID(editor)` returns the "Surface"
  node. `LWNodeInputFuncs.byIndex` on it gives
  `[null, Material, Normal, Bump, Displacement, Clip]`, but the UI
  shows six inputs ending in OpenGL - so input `byIndex` on the root
  looks 1-based (index 0 empty, last input missed). The Principled
  BSDF's own 27 inputs enumerated correctly from 0, so this is not
  yet understood; match inputs by name, not position.
- `LWNodeEditorFuncs.getInputByName(root, "Material")` accepts the
  arguments but returns None - probably expects a different first
  argument. Unused.

`lw_connect_nodes` (Principled BSDF (1).Material -> Surface.Material on
CONNECTOR) was then run live twice. Both times `connect` returned None
with no exception, and the first run confirmed the connection is real:
the Surface Editor's Material field changed from "(none)" to
"Principled BSDF". But both times Layout's UI then froze completely
and had to be killed from Task Manager - while `lw_ping` kept
answering "pong", so the UI hung, not the ring listener. Run 1 had the
Node Editor open (it never drew the wire; a blank white window appeared
at Layout's top-left); run 2 had it closed, ruling out a stale Node
Editor as the cause. The Surface Editor was open and the viewport was
in Textured Shaded Solid both times. Making the same connection by hand
in the Node Editor does not freeze.

A third, isolating run closed both the Surface Editor and the Node
Editor and switched the viewport to Wireframe before calling connect.
Layout froze immediately anyway - the UI stopped responding and Alt+Tab
could no longer bring its window forward - before any editor was
reopened. So connect itself triggers the freeze; it is not a redraw or
re-evaluation of the edited surface by an open editor or shaded
viewport afterwards.

`lw_connect_nodes` is therefore kept in `server.py` for reference but
deliberately NOT registered as an MCP tool, with the freeze documented
in its docstring. Remaining untested ideas: check
`LWNodeInputFuncs.connectedOutput` right after connect to see whether
the link is half-made (only useful if a freeze can be avoided long
enough to read it); or avoid `connect` entirely by building the graph
by hand once, saving it as a node preset, and applying it via
`LWNodeEditorFuncs.load`.

### Step 3: save/load - wiring without `connect` (works)

Option 2 from above: instead of connect, write a surface's whole node
graph to a file and load one back. A zero-arg signature probe
(`lw_probe_node_io`) confirmed the pieces, matching the C SDK:
`LWNodeEditorFuncs.save(editor, saveState)` / `load(editor, loadState)`
(also `copy(a, b)` and `reset(editor)`, untested), with the state
objects from `LWFileIOFuncs.openSave(path, mode)` /
`openLoad(path, mode)` and released by `closeSave`/`closeLoad(state)`;
modes are the `LWIO_*` constants (`LWIO_ASCII`, `LWIO_BINARY`,
`LWIO_OBJECT`, `LWIO_SCENE`, ...).

`lw_probe_save_node_graph` (ASCII mode) writes plain, readable text:
a `{ Root }` header, then `{ Nodes }` with one `Server "<type>"` +
`{ Tag ... Name "<node_name>" ... { Data } }` block per node (Data holds
every input value), then a `{ Connections }` block naming each wire by
name only:

```
{ Connections
  NodeName "Surface"
  InputName "Material"
  InputNodeName "Principled BSDF (1)"
  InputOutputName "Material"
}
```

Saving only reads the scene. Live test of `lw_probe_load_node_graph`:
CONNECTOR started as Surface/Input/Standard (1) with Standard wired to
Material (confirmed by a save). Loading a template saved earlier from a
hand-wired Principled BSDF graph returned None with no exception, and a
save straight afterwards was byte-for-byte identical to the template:
load REPLACES the graph (no duplicate nodes) and restores its
connections. Layout stayed fully responsive - unlike all three connect
runs. The open Surface Editor still showed "Standard" until it was
closed and reopened, then showed "Principled BSDF": load does not
refresh an open Surface Editor, but the change is real.

Two side findings: the surface's hand-wired state was lost on Layout
restart even after saving the object, so the saved graph file - not
the object - is what reliably carried the setup between sessions here;
and the root block reads `Disabled 1` in every save so far, meaning
unknown.

This makes a real wiring tool possible: save the graph, rewrite its
`{ Connections }` block (and add nodes via `lw_add_node` first if
needed), load it back - the same end state as connect, without calling
it.

### Step 4: shipping it - and the real culprit, `addNode`

`lw_connect_nodes` was rebuilt on save/load: check every name against
the live graph, save the graph as ASCII, rewrite its `{ Connections }`
block, load it back, then save again and report the connections
LightWave actually has. `lw_disconnect_nodes` is the same with the
wire removed.

Its first live run hung: the listener received the request and never
answered (pings queued behind it), while Layout's UI stayed responsive
- the reverse of the connect freezes - and the surface's Material came
up "(none)", i.e. load had got partway. The file it was loading was
byte-for-byte identical to the template that had loaded fine, so the
difference was the circumstances. Two candidates: (A) `Principled BSDF
(1)` had just been created by `lw_add_node` (`addNode`), whereas the
successful load created it itself; (B) save, rewrite and load ran in
one request rather than three. A separate `lw_add_node` + probe load
reproduced the hang - (A). But the successful load had also run over a
same-named pre-existing node (`Standard (1)`), so name clashes weren't
the issue; the decisive test was the same load over a Principled BSDF
added by hand in the Node Editor, which worked (byte-identical result,
listener fine). So: **nodes created by `LWNodeEditorFuncs.addNode` look
normal but poison the graph - a later `load` never returns.** At least
two, possibly all three, of the connect freezes also involved an
addNode-made node, so connect itself may well be fine; that was not
re-tested, since the save/load route made it unnecessary.

With no addNode-made nodes in the graph, `lw_disconnect_nodes` and
`lw_connect_nodes` then worked first time, live, each verified by
LightWave's own re-saved graph: Principled -> Material removed (a file
with no `{ Connections }` block does clear all wiring); Standard (1) ->
Material connected; a second wire (Input.Item ID -> Principled
BSDF (1).Roughness) added alongside it and removed again (multiple
wires are simply repeated four-line groups in the one block).

`lw_add_node` was then rebuilt the same way, never calling addNode:
append a minimal node block - `Server`/`RealName` = the type, `Name` =
"<type> (N)" with N one past the highest existing instance,
`Coordinates 0 0`, and an empty `{ Data }` (as Surface and Input are
saved) - and load. Live: it created `Principled BSDF (1)` whose saved
data was identical to a hand-added node's (all 27 input defaults), the
only difference being a missing `Placement 3` display line; then
`lw_connect_nodes` wired it into Surface.Material, the listener stayed
up, and the user confirmed the Surface Editor (after reopening) showed
Principled BSDF, the Node Editor showed the wire, and Layout stayed
responsive. The new node does land at the graph's origin, overlapping
others - cosmetic, accepted.

The five temporary probes behind steps 2-4 (`lw_probe_node_output_enum`,
`lw_probe_connect_handles`, `lw_probe_node_io`,
`lw_probe_save_node_graph`, `lw_probe_load_node_graph`) are removed now
that the shipped tools cover them. Still open: `destroyNode` and
`setXY` (both presumably doable the same way - drop a node's block, or
edit its `Coordinates`), and what the root block's `Disabled 1` means.

### Step 5: `lw_remove_node`

Done the same way, never calling `destroyNode`: drop the node's block
from `{ Nodes }` - from its `  Server "<type>"` line to the first line
that is exactly `  }` (the Tag close; all attribute data inside is
indented deeper), matched by its Tag-level `    Name "<node_name>"`
line - plus every `{ Connections }` entry naming it on either end, then
load and re-save to confirm. "Surface" and "Input" are refused, and
`node` has no default so a missing argument can't delete anything.

Confirmed live, each step verified by LightWave's re-saved graph: with
Principled BSDF (1) added and wired to Surface.Material, removing the
unwired, LightWave-created `Standard (1)` left the Principled wire
intact; removing the wired `Principled BSDF (1)` reported its wire
under `wires_removed` and left just Surface and Input; removing
"Surface" was refused. The user confirmed the reopened Surface Editor
showed Material "(none)" and Layout stayed responsive. `Disabled 1`
remains unexplained.

### Step 6: `lw_move_node` and `lw_add_node` x/y

Same route again, never calling `setXY`: rewrite the node block's
Tag-level `    Coordinates x y` line, load, re-save to confirm.
`lw_add_node` gained optional `x`/`y` for the line it already writes.

Live test, with an added Principled BSDF moved to 200, 0 and
`Standard (1)` to -200, 100 (both confirmed in the re-saved graph): in
the Node Editor, Principled ended up far LEFT of Input and Standard far
RIGHT and lower - so x runs backwards (larger = further left) and y
runs downwards in that frame, at roughly 1.5-1.9 px per unit at 100%
zoom. Surface and Input (stored at -10, -10 and -30, -10; Input's block
also carries `Placement 1`) didn't fit that scale cleanly, and Surface
turned out hidden behind Input.

A second move of Standard to -400, 100 then reported `before` as
-421, -185, not the -200, 100 just set: opening the Node Editor makes
LightWave rewrite the stored coordinates in its own frame. That also
explains the template file holding 0, 0 for nodes placed apart by hand.
Measured against Input in screenshots before and after (the view had
scrolled), the +21, +285 change moved Standard about 22 px left and
279 px up - roughly 1 px per unit, with BOTH axes backwards (larger y
= further up) in the opened-editor frame. Direction is predictable;
exact screen placement isn't, so the tool is documented for spacing
nodes apart, with Tidy Nodes for real layout. This move also ran with
the Node Editor OPEN - the first load done that way - and Layout stayed
responsive (the editor needed reopening to show the change).

### Step 7: input values - `lw_get_node_values` / `lw_set_node_input`

The saved graph also holds every input's value, inside each node's
`{ Data }` as one `{ Attr }` block per input: `Name "<input>"`, `Tag`
lines (`Tag "FORMAT"` gives the units), then `{ Value` and the value in
one of three shapes - `"vparam"` / `{ Value` / `1` / one number;
`"vparam3"` / `{ Value` / `3` / three numbers; or `"int"` / one whole
number. Units are internal: Percent is a fraction (Roughness 10% =
0.1), Color 0-1 per channel (200/255 = 0.784), Distance in metres.
Principled BSDF stores 24 values; its wire-only sockets (Projection,
Normal, Bump) have none. Nothing in the two graphs examined fell
outside those shapes; an enveloped input presumably would, and the
tools refuse anything that doesn't match exactly.

`lw_get_node_values` saves and parses (read-only) - which finally
reads a never-enveloped parameter's value, the long-standing gap
`lw_get_node_inputs` (the evaluate_* calls need render context) and
`lw_get_node_channel` (envelopes only) left. `lw_set_node_input`
rewrites one value line, loads, re-saves, and reports `before`/`value`/
`set`, with a `warning` if a wire feeds the input.

Live: on a freshly added and wired Principled BSDF, all 24 defaults
read back (Color 0.502 x3, Roughness 0.1, Refraction Index 1.5, ...);
Color set to [1, 0, 0] and Roughness to 0.35 both confirmed by the
re-save; a one-number Color was refused with nothing changed. The user
confirmed the reopened Surface Editor showed Color 255 0 0, Roughness
35.0%, and the untouched Subsurface Color as 128 128 128 (= 0.502),
confirming the unit conversion. Not checked: whether the change shows
in a render - the user judged the Surface Editor confirmation enough
(the shaded viewport didn't visibly change, but the object visible
there may not use CONNECTOR).

Known limit, logged for later as `ROADMAP3.md` Known misses #11:
enveloped (animated) inputs. Only the three plain value shapes have
been seen; an enveloped input's stored shape has never been inspected,
and the "unsupported"/refuse path that handles it has never run live.

## Antialiasing (ROADMAP3.md "Remaining work" #2)

The earlier render-globals pass (item 3) surveyed the `Antialiasing`
family but found no UI match under Render Properties. The controls are
in **Camera Properties** instead (the stubs sit among the camera's
film/motion-blur commands): Minimum Samples, Maximum Samples, Adaptive
Sampling (checkbox), Threshold, Filter Radius.

Command names came from Cmd History while the user changed each
control by hand - several are not what the stub names suggest:

| Camera Properties control | Logged command |
| --- | --- |
| Minimum Samples | `MinAntialiasing <n>` |
| Maximum Samples | `MaxAntialiasing <n>` |
| Adaptive Sampling checkbox | `AdaptiveSampling` (no argument - a toggle) |
| Threshold | `AdaptiveThreshold <value>` |
| Filter Radius | `Oversampling <value>` |

Each is preceded by `SelectItem 30000000` - they act on the selected
camera, so the tool selects by numeric ID as `lw_set_camera` does. The
`MinimumSamples`/`MaximumSamples` stubs, which look like the obvious
match, are not what this UI uses.

The reconstruction filter (Gaussian/Mitchell/Lanczos...) is not in
Camera Properties: it's a per-buffer "Common" setting in Render
Properties > Buffers, and changing it by hand logs nothing in Cmd
History (nothing on that tab does). The `ReconstructionFilter(level)`
stub exists but was not tried; left read-only.

Read-back: the SDK header (`lwrender.h`) gives LWCameraInfo
`minSamples`/`maxSamples`/`overSampling` (id, time) per camera, and
LWSceneInfo `adaptiveSampling`/`adaptiveThreshold`/
`min/maxSamplesPerPixel` plus `filter`, whose bits 1-5 are the
reconstruction filter (1-3 Box, 4-6 Gaussian, 7-9 Mitchell, 10-12
Lanczos; standard/sharp/soft). `lw_get_antialiasing` reads all of them;
`lw_set_antialiasing` sends the commands, then reads back and returns
the state. Because `AdaptiveSampling` only toggles, it reads the
current state first and sends it only when the state must change.

Live, with Camera Properties and Cmd History open: the initial read
matched the UI exactly (1/8, adaptive on, 0.01, radius 0.5) and decoded
the filter as Gaussian (`filter` 8), matching Render Properties. One
call set min 2, max 16, threshold 0.05, radius 0.6 - all four read
back. Adaptive off -> sent `AdaptiveSampling`, read 0; off again ->
sent nothing; on -> sent it, read 1. The user confirmed Camera
Properties showed 2/16/ticked/0.05/0.6 and Cmd History showed exactly
those commands (`AdaptiveSampling` twice). Side finding: with adaptive
off, LWSceneInfo's `maxSamplesPerPixel` dropped to the minimum (2) while
the camera still held 16 - LightWave renders at the minimum sample
count when adaptive sampling is off.

## Render tab quality settings (ROADMAP3.md "Remaining work" #3)

Planned as "switch render engines (`RenderAlgorithm`/`RenderMode`)".
Live, that turned out not to exist here: Render Properties > Render's
renderer dropdown lists only "VPR" ("LightWave VPR Renderer, Version
2019"). What the tab does offer is a set of speed-vs-quality controls,
so the item was reframed around those.

Command names from Cmd History while the user changed each control by
hand (dragging a spinner logs one command per step - harmless):

| Render tab control | Logged command |
| --- | --- |
| Raytrace Shadows | `RayTraceShadows 0/1` (explicit value, not a toggle) |
| Diffuse Bounces | `DiffuseBounces <n>` |
| Ray / Transparency / Reflection / Refraction Recursion Limit | `RayRecursionLimit` / `TransparencyRecursionLimit` / `ReflectionRecursionLimit` / `RefractionRecursionLimit <n>` |
| Ray Precision | `RayPrecision <v>` |
| Reflection / Refraction / SSS Samples | `ReflectionSamples` / `RefractionSamples` / `SubsurfaceScatteringSamples <n>` |
| Global Mipmap / Flare / Light / Edge | `GlobalMipmapMultiplier` / `GlobalLensFlareIntensity` / `GlobalLightIntensity` / `GlobalEdgeMultiplier <v>` |
| Edge Vertical Points | `EdgeVerticalPoints <n>` |
| Diffuse / Reflection / Refraction Limit | `DiffuseLimit` / `ReflectionLimit` / `RefractionLimit <v>` |
| Enable Despike / Despike Tolerance | `EnableDespike 1/0` / `DespikeTolerance <v>` |
| Noise Filter (Off / On - CPU / On - GPU) | `NoiseFilter 0/1/2` |
| Polygon Intersection Mode (Fastest / Watertight / Double Precision) | `RenderAlgorithm 0/1/2` |
| Render Tile Size / Multithreading Limit | `RenderTileSize` / `RenderThreads` (already wrapped) |

So `RenderAlgorithm` is the polygon intersection mode, not an engine.
The `NoiseFilter` stub takes no arguments although the real command
takes one (the same stub-bug class as `SetRenderDisplay`), so
`lw_set_render_options` sends every command raw via `_send_command`.
`RayTraceReflection`/`RayTraceRefraction` weren't logged that session
but follow `RayTraceShadows`' shape - confirmed live below.

Read-back from LWSceneInfo (`lwrender.h`): `renderOpts` LWROPT bits
(shadow 0, reflect 1, refract 2, transparency 14, occlusion 17),
`recursionDepth`, LW2018's `transparencyDepth`/`reflectionDepth`/
`refractionDepth`/`reflectionsamples`/`refractionsamples`/
`scatteringsamples`, and `radiosityIndirectBounceCount`. Ray
precision, polygon intersection, noise filter and despike have no
field.

Live, with the Render tab and Cmd History open: the initial read
matched the UI (shadows/reflection/refraction on, recursion 6/6/4/4,
samples 1/1/1, bounces 2). One call then sent 15 commands - shadows on,
reflection off, recursion 12/8/6/7, bounces 3, samples 2/3/4, precision
7.5, despike on at 0.85, Watertight, GPU noise filter. Every readable
value read back as sent (reflection off - so `RayTraceReflection`
works), `radiosityIndirectBounceCount` followed Diffuse Bounces 2 -> 3
(confirming the mapping), but `raycutoff` stayed 0.01 throughout, so it
is NOT Ray Precision. The user confirmed precision 7.5 and despike in
the UI, and Cmd History listed all the commands in order.

`NoiseFilter 2` (GPU) popped a modal LightWave error, "A supported GPU
is not available for Noise Filtering", that blocked Layout until the
user clicked OK; LightWave then logged `NoiseFilter 0` itself and left
the filter Off. That confirms 2 = GPU, but a value that can freeze
Layout on any machine without a supported GPU isn't safe to offer, so
`noise_filter` accepts only "off"/"cpu". Watertight = 1 (inferred from
list order) was confirmed by switching to Double Precision (2) and back
(1), the user checking the dropdown after each.

`RenderMode(renderintegrator)` stays unwrapped: with only VPR
available there's nothing in the UI to verify it against.

## Colour space (ROADMAP3.md "Remaining work" #4)

The settings live in Edit > General Options > **CS** tab. Every
per-slot stub in the bundled command list takes no arguments, but Cmd
History (user changing each control by hand) shows they all take a
value - the same stub-bug class as `NoiseFilter`/`SetRenderDisplay` -
so `lw_set_color_space` sends them raw:

| CS tab control | Logged command |
| --- | --- |
| Picked Colors | `ColorSpaceSurfaceColor <name>` |
| Light Color | `ColorSpaceLightColor <name>` |
| Palette / 8-bit / Float Files | `ColorSpacePaletteFiles` / `ColorSpace8BitFiles` / `ColorSpaceFloatFiles <name>` |
| Alpha | `ColorSpaceAlpha <name>` |
| Display | `ColorSpaceViewer <name>` |
| Default Final Render | `ColorSpaceOutput <name>` |
| Default Buffer | `ColorSpaceOutputBuffer <name>` |
| Embedded Alpha Channel | `ColorSpaceOutputAlpha <name>` |
| Auto Sense on Load / Color Correct OpenGL / Affect Color Picker / Convert 8-bit to Float | `ColorSpaceAutoSense` / `ColorSpaceCorrectOpenGL` / `ColorSpaceAffectPicker` / `ColorSpace8BitToFloat 1/0` |

(Palette Files wasn't changed that session; it follows the same
pattern.) Names are as the UI spells them: `Linear`, `sRGB`, `rec709`,
`Cineon`, `ciexyz`.

Read-back: `lwcolorspace.h`'s LWColorSpaceFuncs - read-only calls only:
`colorSpaceName(LWCOLORSPACETYPES)` per slot,
`getColorSpaceBoolean(name)` for the checkboxes, and
`numberOfColorSpaces`/`nameOfColorSpaces` per layer for the valid
names (RGB: Linear, sRGB, rec709, Cineon, ciexyz; Alpha: Linear, sRGB,
rec709). The header's own `setColorSpace`/`setColorSpaceBoolean` were
deliberately not used, in favour of the Cmd-History-verified commands.
`lw_set_color_space` matches each requested name case-insensitively
against the live list before sending anything, so an unknown name
never reaches LightWave (whose reaction is untested and could be a
modal dialog, as `NoiseFilter 2` and `addNode("Constant")` were).

Live: after a Layout restart the read showed every slot Linear and all
checkboxes off, matching the tab - the values the user had set by hand
in the previous session were gone, so these preferences did not
persist. `colorSpaceName(lwcst_output_buffer)` returns null although
the tab shows Default Buffer's value, so that slot can't be read back;
the two VPR slots (not on the tab) return null too. Display and Final
Render set to sRGB (Final Render requested as "srgb") and Auto Sense
on all read back and matched the tab and Cmd History; "bogus" was
refused with nothing sent; restoring everything to Linear with all four
checkboxes off read back correctly.

## Light falloff read-back, resolved (ROADMAP3.md Known misses #1)

Long documented as "`lw_get_light_info` falloff is a stale read that
never reflects `lw_set_light`'s writes". Re-investigated with the SDK
header now unpacked locally and Cmd History:

- `lwrender.h` defines only `LWLFALL_OFF 0` / `LWLFALL_ON 1` for
  `LWLightInfo.falloff()`, and LightWave 2019's Intensity Falloff
  dropdown has exactly two options, Off and Inv Distance^2, logging
  `LightFalloffType 0` / `LightFalloffType 1`. The original test sent
  `falloff_type=2` (from older LightWave's longer list), which the UI
  showed as Inv Distance^2 - i.e. any non-zero value means "on".
- With Light Properties open, `lw_set_light(falloff_type=0)` changed the
  light (the panel showed Off only after being closed and reopened) but
  `lw_get_light_info` kept reading 1 - and the panel then stopped
  responding: it couldn't be closed normally, and only reopening it from
  the Scene Editor showed the current value. Layout needed a restart.
- After the restart, with the panel closed for each read: hand changes
  read back correctly (Off -> 0, Inv Distance^2 -> 1), and so did
  `lw_set_light` writes (0 -> 0, 1 -> 1). Cmd History showed a hand
  change and the tool's write log the identical `SelectItem 20000000` /
  `LightFalloffType <n>`.

So the reader was never wrong: the open panel was. Every earlier test
had kept Light Properties open to watch the change. `lw_set_light` now
refuses `falloff_type` values other than 0/1, and both light tools'
descriptions (plus USAGE.md) warn to close Light Properties before
changing falloff.

## Animated node inputs (ROADMAP3.md Known misses #11)

Expected an enveloped input to appear in the saved graph in a new
shape that `lw_get_node_values` would report as "unsupported". Live,
with Principled BSDF's Roughness enveloped by hand (Graph Editor keys:
frame 0 = 10%, frame 30 = 50%), it still came back as a plain `"vparam"`
`0.1`: the envelope isn't in the node's saved `{ Attr }` data at all.
`lw_get_node_channel` read both keys exactly - the animation lives in
the surface's channel groups (surface `chanGrp` -> "Nodes" -> the
node's group -> one channel per enveloped input), and an input only has
a channel once it's enveloped.

So the value tools were silently misleading for animated inputs:
reporting a static value the envelope overrides, and letting
`lw_set_node_input` change a value that would have no effect. Fixed by
factoring `_get_node_channel`'s channel walk into `_node_envelopes`
(all of a node's enveloped channels and their keys) and matching each
input to its channel - by exact name, or `"<input>.<something>"` for
multi-value inputs such as colours, whose per-component channel names
haven't been seen live yet (offline-checked that "Specular" doesn't
match "Specular Tint"):

- `lw_get_node_values` reports `enveloped` for every input, plus
  `envelope` (the keys) for animated ones.
- `lw_set_node_input` refuses an animated input, listing its keys.

Live: before the envelope, all 24 inputs read `enveloped: false` (a
node with no channel group of its own is handled); after it, only
Roughness read `true`, with both keys. Setting Roughness was refused;
setting Metallic to 0.25 worked - and since every node write reloads
the whole graph from text, the envelope was checked again afterwards:
still present by the channel read, and the user confirmed the Surface
Editor still showed Roughness's E button lit with both keys in the
Graph Editor, and Metallic at 25%.

Still open: writing animation keys, which would need the SDK's
LWEnvelopeFuncs editing calls - unused and untested here, so not
attempted given this project's record with the node SDK's mutators.

## Fog commands have no effect (ROADMAP3.md Known misses #2)

`FogColor` had been logged as "accepted but the swatch never updates -
no-op or redraw quirk?". The SDK has a fog reader, `LWFogInfo`
(`lwrender.h`: `type`, `flags`, and `minDist`/`maxDist`/`minAmt`/
`maxAmt`/`color` as functions of time), so `lw_get_fog` was added to
settle it by read-back, and `lw_set_fog` was made to read back too.

Live, with Volumetrics enabled (the checkbox was already on after a
Layout restart - no `EnableVolumetrics` in Cmd History):

- `lw_set_fog` sent fog type 2, distances 1/20, amounts 0.1/0.8 and
  red: Cmd History logged all six (`FogType 2` ... `FogColor 1 0 0`),
  but the panel still showed Off/0 m/1 m/0%/100%/white and
  `lw_get_fog` read the same defaults.
- `FogType 1` alone, twice, with the panel open: logged, no change.
- The user set Fog Type to Linear **by hand**: Cmd History logged no
  `FogType` at all (just `Refresh`), and `lw_get_fog` then read type 1
  "Linear" - so the reader follows the panel.
- With "Use Legacy Volumetrics" ticked (which also logs nothing), the
  full set of six commands again changed nothing; the read-back still
  showed the hand-set Linear and defaults.

So in this LightWave 2019 setup the `Fog*` commands are accepted and
logged but are no-ops: the panel's fog belongs to the Volume Integrator
plug-in (the Volumetrics tab's "Volumetric" dropdown), whose settings
aren't reachable through those commands. This also explains the
original `FogColor` observation, and means the earlier note that
`FogType 1` "correctly showed Linear" can't be reproduced. `lw_get_fog`
is shipped, confirmed to follow hand changes. `lw_set_fog` was withdrawn
and is back with another way of writing: "Scene-wide settings".

## Per-object global illumination (ROADMAP3.md Known misses #3)

`ObjGIRadiosityTolerance` had been shipped as `lw_set_gi_radiosity_tolerance`
targeting Render Properties' Angular Tolerance, and always failed with
"This option only applies when Global Illumination Mode is set to Monte
Carlo Interpolated" - a mode the Render Properties Type dropdown never
offers. The `Obj` prefix was the clue: the command list has a whole
per-object family (`ObjGIUseGlobal(mode)`, `ObjGIBruteForceRays`,
`ObjGIRaysPerEvaluation`, `ObjGISecondaryBounceRays`,
`ObjGIMissingSampleRays`, `ObjGIRadiosityTolerance`,
`ObjGIMin/MaxPixelSpacing`), and `lwrender.h`'s LWObjectInfo has a
matching getter for each (`giMode`, `bruteForceRays`, `primaryRays`,
`secondaryRays`, `missingSampleRays`, `angularTolerance`,
`minimum/maximumPixelSpacing`).

Cmd History, with the user changing things by hand:

- Render Properties > Global Illumination: ticking Interpolated and
  setting Angular Tolerance to 30 logged nothing (just `Refresh`), and
  the object's own tolerance stayed 20 - the global panel doesn't go
  through commands.
- Object Properties > **Global Illum** tab: a "Global Illumination
  Mode" dropdown - Use Global, Monte Carlo Brute Force, **Monte Carlo
  Interpolated** - logging `ObjGIUseGlobal <n>`.
- Changing the object's tolerance with Enable GI off popped a modal
  "This option only applies when Enable Radiosity is turned on". With
  GI on and the mode Interpolated, setting 30 logged
  `ObjGIRadiosityTolerance 0.1339746`.

0.1339746 is 1 - cos(30 deg), so the first version of `lw_set_object_gi`
converted degrees that way. The read-back disproved it: sending 0.234
stored 0.234, and sending a plain 40 stored 40 (and the Object
Properties panel showed 40.0 deg). The command takes degrees; Cmd
History just displays 1 - cos of the value - it showed the 0.234 as
`8.34465e-06` and the 40 as `0.2339556`.

Live results, each confirmed by `lw_get_object_gi` and then in the
panel: mode 0/1/2 = Use Global / Brute Force / Interpolated; primary
rays 200 (`ObjGIRaysPerEvaluation`), secondary rays 80
(`ObjGISecondaryBounceRays`), pixel spacing 3 / 50, tolerance 40 and
35, brute-force rays 4. `ObjGIMissingSampleRays 20` changed nothing
(stayed 16) and never appeared in Cmd History - LightWave drops it, and
the setting isn't on the tab - so it isn't offered.

`lw_set_object_gi` replaces `lw_set_gi_radiosity_tolerance`. It
selects the object by numeric ID, and before sending anything checks
the preconditions LightWave enforces with modal dialogs: Enable GI on
(read from LWSceneInfo renderOpts' LWROPT_RADIOSITY bit, now reported
by `lw_get_object_gi` as `gi_enabled` - which also gives the Enable GI
toggle a read-back), mode "interpolated" for the interpolated settings
and "brute_force" for `brute_force_rays`. Both refusals were confirmed
live with nothing sent. The scene's Enable GI was on as loaded.

Side fix: `_query` in server.py could raise FileNotFoundError when it
checked the reply file at the instant lw_mcp_ring.py was replacing it
(the ring removes the old file, then renames the new one in) - seen
once on an `lw_ping`. The modification-time check now treats a missing
file as "no reply yet".

## Weight-map test rig (ROADMAP3.md Known misses #5-#9)

Several known misses were blocked only because the test scene had no
real weight-mapped mesh, and none of the objects shipped with LightWave
2019.1.5 has a weight map (checked by scanning every .lwo in the install
for a VMAP WGHT chunk). `test_assets/make_weight_test.py` writes one
directly in LWO2: `WeightTest.lwo`, a 0.2 x 1.0 x 0.2 m column in 10
segments with weight maps "Upper" (0 at y=0 to 1 at y=1) and "Lower"
(the reverse). Verified by parsing the file back and loading it.

Rigging it took two attempts. The first sent SelectItem (bone) +
Position + Rotation + BoneRestLength + RecordRestPosition as parallel
tool calls: none of them appeared in Cmd History, the bones stayed in
their default state, and Layout's UI then went bad (blank viewport,
left mouse button dead) and needed a restart. The second sent the same
kind of commands one at a time, waiting for each - every one logged in
order and worked. Parallel sends over the UDP Command Port are not
safe for dependent sequences (consistent with the dropped/reordered
commands seen in ROADMAP3 item 3).

Rig, in a fresh scene: SelectItem object, AddBone WT_Lower, AddChildBone
WT_Upper; SelectItem WT_Lower, Rotation 0 -90 0 (bones default to
pointing along +Z), BoneRestLength 0.5; SelectItem WT_Upper, Position
0 0 0.5 (in its parent's space), BoneRestLength 0.5; RecordRestPosition
for each. Both bones came out active. Saved as `WeightTest_rig.lws`
after stripping the three lines LightWave writes with absolute paths
(SaveRGBImagesPrefix, SaveAlphaImagesPrefix, ContentDir); the cleaned
scene reloads correctly with the Content Directory set to test_assets.

Weight maps (#7): `lw_set_bone(weight_map_name="Upper")` on WT_Upper,
then Rotation 45 0 0 - the upper half of the column followed the bone
with a bend at the joint. `lw_toggle_bone_flag("weight_map_only")` -
logged, no error dialog (a map was assigned) - turned that into a gentle
lean of the whole column. Switching to "Lower" straightened the top:
those points have weight 0 in "Lower", and the bottom points, though
weighted 1, sit on WT_Lower, which dominates there.

Bone twist (#9): on WT_Upper's Bones panel the Bone Type dropdown lists
only "Z axis" and "Joint"; choosing Joint by hand logged `BoneType 1`
and enabled the Twist checkbox, which logged a bare `BoneTwist` (a
toggle). `lw_set_bone_deform(twist=0.5)` then logged `BoneTwistAmount
0.5` and the panel showed "Twist: 50.0%", no dialog. So the earlier
"does not apply to the current bone type" refusal was the Z axis type.
`lw_set_bone` gained `bone_type` ("z_axis"/"joint", sent raw as
`BoneType <n>`); 1 = Joint confirmed, 0 = Z axis by list order.

Endomorph bake (#5): with WT_Upper back to Z axis, map "Upper" and
weight-map-only off (the clear 45-degree bend), `lw_save_endomorph
("WeightTest", "Bent")` logged `SelectItem 10000000` / `SaveEndomorph
Bent`, no dialog. To check the result objectively, `lw_save_object`
wrote a copy to a temp file (LightWave saves LWO3), parsed back: a new
`VMAP MORF "Bent"`, 40 of 44 points (unmoved ones omitted), offsets
~0 at y = 0.1-0.3, (0.06, 0.03) at 0.6, (0.18, -0.16) at 0.8, (0.31,
-0.05) at 0.9 - matching the bend. The weight maps were preserved.

Bone mode / UseMorphedPositions (#6): the Bones panel's dropdown under
Falloff Type lists Full Bones, Full Bones (Morphed Positions), Faster
Bones, Limited Bones. Choosing Limited by hand logged `BoneMode 3`.
`BoneMode 0` then showed Full Bones; `UseMorphedPositions` (bare) was
accepted with no dialog and the dropdown showed "Full Bones (Morphed
Positions)"; `BoneMode 2` showed Faster Bones; `BoneMode 1` showed Full
Bones (Morphed Positions). So "Use Morphed Positions" is a mode, and the
old "not supported with the current bone mode" refusal came from the
rigs being in Faster Bones. `lwrender.h` lists only LWBONEMODE_FULL 0 /
FASTER 1 / LIMITED 2, but `LWObjectInfo.boneMode` read back 0, 1, 2, 3
for the four modes - the same numbering as the command, so the header is
out of date. New `lw_set_bone_mode` / `lw_get_bone_mode` set and read
the mode by name; all four round-trips confirmed.

Side note: `lw_save_object` behaves like Save As - after saving a copy
to a temp file, the scene's object was renamed `WeightTest_baked` and
pointed at the copy (the repo's WeightTest.lwo was untouched). Layout
was restarted without saving before continuing.

Muscle flexing (#8): on WT_Upper, both boxes started unticked; clicking
Muscle Flexing logged `BoneMuscleFlex`, clicking Parental Muscle Flexing
logged `BoneMuscleFlexParent`. Then `lw_toggle_bone_flag("muscle_flex")`
unticked only Muscle Flexing, and `("muscle_flex_parent")` only Parental
Muscle Flexing. Independent one-to-one toggles, like the joint-comp and
bulge pairs; the earlier note that `muscle_flex` ticked both was wrong.

## Node animation keys

Reading a node input's animation already worked (`lw_get_node_channel`,
via the surface's channel groups). Writing uses the same envelopes and
`lwenvel.h`'s key calls: `createKey(env, time, value)`,
`destroyKey(env, key)`, `findKey(env, time)`, `keySet(env, key, tag,
value)`. A zero-argument probe (Python rejects the call before anything
reaches LightWave) confirmed the argument counts match the header, and
listed the tags: LWKEY_VALUE 0, LWKEY_TIME 1, LWKEY_SHAPE 2, plus
tension/continuity/bias, tangents and params.

`lw_set_node_key(node, channel, frame, value)` changes the key at
`frame` (findKey + keySet LWKEY_VALUE) or adds one (createKey);
`lw_delete_node_key` uses findKey + destroyKey and refuses a missing key
or an envelope's last key. Both refuse an unanimated input (listing the
animated ones) and report every key afterwards. The channel walk was
split out of `_node_envelopes` so read and write share it.

Live, on CONNECTOR's Principled BSDF with Roughness keyed 0 -> 10%,
30 -> 50% by hand: before the envelope existed, the tool refused ("isn't
animated"). Then frame 30 set to 0.7 ("changed") - the Graph Editor
showed "Value = 70.00 %"; a key added at frame 15 = 0.3 ("added", keys
in time order) - the Graph Editor showed it, curve passing through;
frame 15 deleted ("deleted") - the curve went back to two keys; deleting
it again was refused. No dialogs, and Layout stayed responsive
throughout - including edits made with the Graph Editor and Surface
Editor open, unlike the light-falloff case.

Not done: adding an envelope to an input that has none. `LWEnvelopeFuncs
.create` exists, but the envelope would also have to be attached to the
node input, and nothing found so far does that.

## mcp 1.x and 2.x

The first GitHub test run failed because a fresh install picked up mcp
2.x, which renamed `FastMCP` to `MCPServer` (in `mcp.server.mcpserver`);
`mcp[cli]` was pinned below 2 as a stopgap. Everything server.py uses is
otherwise unchanged between the two: the constructor name argument,
`@mcp.tool()` (still returns the function), `run()` defaulting to
stdio, and async `list_tools()`; both need Python 3.10+. So server.py
now imports `MCPServer` and falls back to `FastMCP as MCPServer` on 1.x,
and the pin is `>=1.20,<3`.

Checked with both 1.28 and 2.3: all unit tests pass, and starting
server.py as a stdio subprocess (as Claude Desktop does), initializing a
session and listing tools returns all 86 tools. That startup check is now
`tests/repo_checks/test_server_starts.py`, and CI runs the whole suite
once per mcp major version (8 jobs: 2 OSes x 2 Pythons x 2 mcp
versions). The 2.x client library also renamed `serverInfo` to
`server_info` - only the test's client code needed that.

## Content type directories (ROADMAP3.md Known misses #10)

Only "Objects" had been confirmed; the other names were copied from the
Preferences > Paths labels. Changing a folder by hand in that tab logs
no command (only `GeneralOptions` when it opens), so Cmd History
couldn't help. The SDK has a reader instead: the Directory Info global,
`LWDirInfoFunc(type)` in lwhost.h, exposed in Python as
`lwsdk.LWDirInfoFunc(type)`. New `lw_get_content_directories` reads it.

The reader recognises the no-space SDK names and returns nothing for
the panel labels with spaces: with the user's hand changes in place,
`ColorTables`, `ImageCache`, `VertCache`, `Output` and `Backup` returned
the folders they'd chosen; "Color Tables", "Image Cache", "Vert Cache",
"Output Directory", "Backup Directory" returned null. The panel label is
"Vertex Cache", not "Vert Cache" as the old docstring said.

Then each type, in a script using server.py's own sender and reader,
one command at a time: ContentTypeDirectory <type> <test folder>, read
back, restore the original, read back. Settable and restored exactly
(18): Scenes, Objects, Images, Envelopes, Motions, Previews, Surfaces,
Nodes, Shaders, Dynamics, Rigs, Sounds, Lights, Radiosity, ColorTables,
VertCache, GridCache, Backup. No effect: Hierarchies (reads back as the
Scenes folder - LightWave's docs say it follows Scenes), Animations,
and Output (tried "Output" and "Renders", with existing and new
folders) - all silent, no dialog.

A folder with a space must be quoted: unquoted, it is cut at the first space,
and the tool used to report the cut value without complaint. The test folders
above had no spaces. Confirmed live on a folder setting:

- `"D:\a b\c"`, `"sub folder"` and network paths arrive whole, without quotes.
- A final backslash escapes the closing quote (`"D:\a b\"` read back ending in
  a quote), so it is doubled.
- The read-back must now match what was asked, or the tool returns an error.

Image Cache was tried with `ImageCacheDirectory <dir>` and then
`ContentTypeDirectory ImageCache <dir>`. Neither read back as changed -
but one of them had popped a modal dialog (shown once; its text wasn't
noted), and after the user dismissed it the Image Cache field held the
test folder. So Image Cache can be set by command, but only through a
dialog that blocks Layout until someone clicks it - which command
triggers it isn't known. Refused for that reason, like the GPU noise
filter.

`lw_set_content_type_directory` now accepts the 18 names plus the four
differing labels, refuses the unsettable ones (and unknown names)
before sending, and returns the folder read back afterwards. The user's
test changes were restored and the test folder removed; Image Cache,
still pointed at the (now deleted) test folder and was reset by hand.


## Render output (ROADMAP4.md category 1)

Goal: make a render land in a file of your choosing. The commands in the
ROADMAP4 list (`SaveRGB`, `SaveRGBPrefix`, `SaveAlpha`, `SaveAnimation`...)
are the old Output-tab settings. They did nothing in 2019.1.5:

- `SaveRGBPrefix <path>` and `SaveRGB 1`, sent with arguments (the stub
  declares none for the first), changed nothing on the Output tab and
  logged nothing in Cmd History. Layout didn't complain either.
- Editing the Output tab by hand (Save checkbox, File Format, Use
  Preferences Output Path, Base Save Path, Base Filename) logged no
  command at all. The tab is a per-buffer table (Final_Render, Alpha,
  Multi-Layer, Animation) rather than the old single RGB/Alpha pair.

Route found instead: `lwbufferset.h` in the SDK zip (`LWBufferSetGlobal`,
global "Buffer List Global") has `setOutputPath`, `setFilename`,
`setSaveFormat`, `setBufferFlags` and getters for each; Layout's own set
is reached with `create(-1)` and must not be destroyed. The Python
binding has all of them. Explored in three steps, asking before each:
method names only, then `create(-1)` plus `numberOfGroups` (1 group),
then every buffer's record. The read matched the Output tab exactly
(Final_Render: LW_PNG32, a custom folder, filename `%mcptest%_%###%`,
Save on, Use Preferences Output Path off). 56 buffers in all.

Write test, on Final_Render: path set to a scratch folder, filename
`mcp_test_%###%`, read back correctly. Then:

- `RenderFrame` wrote no file. Neither did `RenderScene` the first time:
  the format was unset (null), and with Auto Frame Advance off the
  status window paused after frame 0 at Abort/Continue ("Output Files:
  none" showed in its header).
- With format `LW_PNG24(.png)` and `AutoFrameAdvance 1`, `RenderScene`
  wrote 96 files, `mcp_test_000.png` to `mcp_test_095.png`, one per
  frame of the default scene. The first one checked out as an 800x600
  8-bit RGB PNG.
- Settings were restored afterwards (empty path and format put a field
  back to null) and `AutoFrameAdvance 0` sent. The test files were
  deleted.

Not done: `notify` (sending `LWBEVENT_CHANGED` so an open Render
Properties follows a change) is untested, and so are Alpha/Multi-Layer/
Animation outputs and the other buffers. The same global has
`setReconstructionFilter`, which suggests ROADMAP4's "reconstruction
filter is read-only" note can be revisited.

A side finding from this session's setup: after the reload that picked up
the new ring code, Final_Render's earlier path/format settings read as
defaults. Whether the reload, the closed panel or something else reset
them wasn't determined.


## Dialog handling (ROADMAP4.md category 12)

`AlertLevel(level)` and `AutoConfirm(on_off)` were suspected to stop the
modal dialogs that have blocked Layout. Neither was in any doc.

- `AlertLevel` is the Alert Level dropdown on Preferences > Display. Cycling
  it by hand logged `AlertLevel 2, 0, 2, 0, 2, 1, 2` in Cmd History, and
  the field ended on Low after a `2`, so 0 = High, 1 = Medium, 2 = Low
  (the list order on screen is High, Medium, Low). Confirmed by the user.
- `AutoConfirm` has no control on any Preferences tab (checked all seven).

Live tests, one dialog at a time, with the user reporting each result:

| Dialog | High | Low | AutoConfirm 1 (Low) |
| --- | --- | --- | --- |
| "This option does not apply to the current light type" (`LightFalloffType 1` on a Distant light) | appears | gone | - |
| Load an object from outside the Content Directory | none | none | - |
| "Change Content Directory?" (load a saved scene from outside it) | appears | appears | gone |

So Alert Level turns error alerts into a status-bar message (a red bar at
the bottom of Layout; seen in the user's screenshots while testing object
properties - the dialog does not appear, but the message does) and does
not touch confirmation questions, and
`AutoConfirm 1` handles the questions. Loading an object does not raise the
content directory question at all on this machine (ROADMAP2 said it did).

Side effect of `AutoConfirm 1`: it answers Yes, so the scene load also set
the Content Directory to the scene's folder. It was set back with
`ContentDirectory`. The scene was cleared, the test file deleted, and
`AutoConfirm 0` / `AlertLevel 1` (Medium) sent afterwards. Neither setting
has a reader, so the "before" values are assumed (the Preferences tab
showed Medium; auto-confirm off was never read).

Shipped as `lw_set_dialog_handling`. The refusals that exist to avoid
dialogs (setting Image Cache, the GPU noise filter...) were not relaxed:
they would need re-testing with these settings on.


## Compositing images (ROADMAP4.md category 10)

The SDK's `LWCompInfo` only has `bg`, `fg`, `fgAlpha` (image ids), and `color` and
`mode`, which read `[0,0,0]` and 0 and never changed with any command, so the ring
reports only the three images (`get_compositing`) plus the whole image list through
`LWImageList` (`get_images`: name, filename, size, alpha, frames). The switches have no
reader; they come from a saved scene copy (`FGDissolve`, `ForegroundKey`,
`LowClipColor`/`HighClipColor`, `FGFaderAlphaMode`, `FirstBackgroundImageSyncFrame`),
parsed by `_compositing_settings`. Probed with the ring read and a scene diff after each
command, on PNG files made for the purpose (Alert Level Low, no dialog appeared):

| Command | Result |
| --- | --- |
| `LoadClip path` | Adds the image to the list; spaces in the path are fine; a file already loaded is not added twice; a missing file does nothing and shows nothing. |
| `SetBackgroundImage name`, `SetForegroundImage`, `SetForegroundAlphaImage` | Take the Image Editor NAME (`red.png`). Any name that is not in the list - `(none)`, `red`, `nosuch.png` - CLEARS the slot; an empty argument does nothing. |
| `EnableForegroundKey 1/0` | Explicit on/off (`ForegroundKey`). Turning it on adds `LowClipColor`/`HighClipColor 0 0 0`; off removes them. |
| `SetLowClipColor r g b`, `SetHighClipColor` | Fractions, stored unclamped (25 50 75, 255 128 0, -1 all stored). Ignored while the key is off. |
| `EnableForegroundFaderAlpha 1/0` | Explicit (`FGFaderAlphaMode`). |
| `SetForegroundDissolve n` | A FRACTION despite the stub's "percentage": 0.4 stores 0.4, 40 is capped at 1, a negative is ignored, 0 removes the line. |
| `SyncImageToFrame n` | `FirstBackgroundImageSyncFrame`; negative is kept, 2.5 is cut to 2. |
| `ChangeClipType id type` | Needs an LWImageID; tried with the image name and with indexes 0-2 and types 0-3 and nothing changed in the scene or the read. Not wrapped. |

The key, dissolve and clip commands change nothing when there is no foreground image, and
the fader nothing without an alpha image; setting the foreground image afterwards writes
`ForegroundKey 0` (the earlier state is not kept). `ClearScene` leaves the image list and
the three slots untouched. There is no command to remove an image, so the ring does it
with `LWImageList.clear` (`remove_image`): the image leaves the list and any slot that
used it is emptied (live).

Tools: `lw_get_images`, `lw_get_compositing`, `lw_load_image`,
`lw_set_compositing_image`, `lw_set_foreground_options`, `lw_sync_background_image`,
`lw_remove_image`. Each write reads first, refuses the cases above before sending, and
reads back.


## Bones extras (ROADMAP4.md category 11)

`LWBoneInfo` was never read by the ring, so every bone setting was a blind write. The
ring now reports it per object (`get_bones_info`, the tool `lw_get_bones`): flags (active,
limited range, strength multiply, weight map only, weight normalization, joint comp and
its parent form, muscle flex and its parent form), type, strength, rest length, rest
position and rotation (radians), falloff, limits, joint comp / muscle flex / muscle bulge
amounts, twist and weight map. Probed on a null with bones, diffing that read after each
command (Alert Level Low, no dialog appeared), and the saved scene where there is no read:

| Command | Result |
| --- | --- |
| `AddBone name`, `AddJoint name` | Add a bone / a joint-type bone to the selected object; a name with spaces works. Bone ids run 40000000, 40010000, 40020000... |
| `AddChildBone name`, `AddChildJoint name` | Add a child of the selected BONE, starting at its tip (rest position 0 0 1 on a length-1 parent). |
| `BoneActive`, `BoneLimitedRange`, `BoneStrengthMultiply`, `BoneJointComp`, `BoneJointCompParent` | Toggles; each flips its flag in the read. New bones start with strength multiply and weight normalization ON and active OFF. |
| `BoneStrength`, `BoneRestLength`, `BoneRestPosition`, `BoneRestRotation` (degrees), `BoneType 0/1`, `BoneMinRange`, `BoneMaxRange`, `BoneJointCompAmounts self parent` | All read back. |
| `BoneFalloffType n` | Changes the falloff of EVERY bone of the object. |
| `NumLimitedBones n` | Kept in every bone mode; 0 is allowed, a negative number is ignored. Read through `lw_get_bone_mode`. |
| `FasterBones` | Flips the object between Full (0) and Faster (2) bone mode; `lw_set_bone_mode` covers it. |
| `BoneMayaStyleDraw` | Toggles `BoneForceDrawAsJoint` in the CURRENT bone's section of the scene file; no SDK reader. |
| `BoneSource id` | Writes `UseBonesFrom <id>` in the selected object's section. `0` removes it, a name or an unknown id is ignored, the object's own id writes its own id. |
| `BoneNormalization` | No change in the flag or the scene on a bone without a weight map, twice. Not wrapped; a weight-mapped mesh was not tried. |
| `AddBoneRestLength n` | No change to any bone's rest length or rest position with 0.5 or -1. Not wrapped. |
| `SkelegonsToBones` | Sent on an object with no skelegons: no change and no dialog. Not wrapped, because the effect needs an object with skelegons made in Modeler. |

Tools: `lw_get_bones`, `lw_add_bone`, `lw_set_bone_flag` (reads, toggles only when the state
differs, reads back; refuses `weight_map_only` without a weight map), `lw_set_limited_bones`,
`lw_set_bone_source` (resolves the name first because an unknown id is silently ignored),
`lw_set_bone_draw_as_joint`. The object-level and per-bone scene settings are read from a
saved copy (`_section_lines` cuts a bone's or object's section out of it); the object's own
bone lines sit in its section BEFORE its first bone.


## Plug-in settings (ROADMAP4.md category 14)

Settings of plug-ins have no reader in the SDK, and `SaveServerDataByItemID` /
`LoadServerDataByItemID` were already dead ends. A saved scene does carry them,
so a copy saved with `SaveSceneCopy` was read after applying plug-ins to a
null and a loaded object.

- Each plug-in is a block `Plugin <class> <n> <name>` ... `EndPlugin`. Its body
  is private to the plug-in: LW_Oscillator writes `Channels 0 0 0.00 4.00` and
  nine rows of five numbers; LW_Jolt nine bare numbers; the Bend deformer
  `Version 2` and five numbers; Tonemap and the nodal displacement a
  brace-structured text; LW_GroundFog thirteen lines of numbers; a Python image
  filter one `PCore <path>` line.
- `n` is the SDK index (`DisplacementHandler 7 LW_Deform::Bend` is index 7 in
  `lw_get_item_plugins`). The built-in deformers use the file classes
  `MeshDeformerHandler` and `MeshModifierHandler` but share the numbering of
  the displacement class, so those are matched by number.
- A disabled plug-in is followed by `PluginEnabled 0`, and a description by
  `PluginUserDescLn <text>`, after `EndPlugin`.
- Item sections start at `AddNullObject <id> <name>`, `LoadObjectLayer <layer>
  <id> <path>`, `AddLight <id>` or `AddCamera <id>`; the id is the same one the
  ring reports. Scene-wide classes (environment, volumetric, pixel and image
  filters) sit after the camera, are not tied to it, and use the SDK class
  names. Masters did not appear in the file.

Shipped as `lw_get_plugin_settings(plugin_class, index, item=)`: it saves the
copy to a temporary folder (not the Content Directory), parses it with
`_parse_scene_plugins`, returns the block's lines with `enabled` and
`description`, and removes the folder. Live on all eight classes; refusals
confirmed for the wrong item, a number that does not exist and a missing item.

Writing a setting back works through the same file: `lw_set_plugin_settings(plugin_class,
index, lines, item=)` saves a copy, replaces the block's body in it (same number of
lines, and line endings are kept), loads the copy and reads the block back.

Findings from trying it on a null with LW_Oscillator and LW_Jolt:

- `LoadScene` did nothing at all with a modified scene unless `AutoConfirm 1` was on: at
  Alert Level Low, with the Content Directory already pointing at the file's folder, three
  attempts changed nothing and no error showed. With AutoConfirm 1 the load happened
  and the scene reported the new file. So the tool sends ContentDirectory, AutoConfirm 1,
  LoadScene, then polls `get_scene_info` until the filename is the copy (up to 20 s),
  and puts AutoConfirm 0 and the old Content Directory back in a `finally`.
- The load changes the scene's filename to the copy. The copy's folder is deleted
  afterwards, so the tool warns to use `lw_save_scene_as`. Not done: giving the scene its
  old filename back, which would mean overwriting the user's file.
- The ring survived the reload (it answered a ping straight after every reload); item ids are preserved (they come from the file); the playhead (frame 12)
  and the per-type content directories came back unchanged. The undo history was not
  tested.
- A plug-in may normalise what it is given: writing 7.5 into Jolt's first line, an
  enumeration, read back as the old value, and the tool reports that as an error with the
  `read_back` lines. A valid change (Jolt's seventh line, 40 to 55) read back as sent.
- Not done: changing the number of lines, which would also be able to corrupt a scene;
  the format of each plug-in is not documented.

## Per-channel motion options (ROADMAP4.md category 3)

The SDK has reads for all of it on `LWItemInfo`: `controller`,
`controllerTrans`, `limits`, `axisLocks`, `param(LWIP_PIVOT / LWIP_PIVOT_ROT)`,
`lookAhead`, `maxLookSteps`. They became the ring read `get_motion_options` and
the tool `lw_get_motion_options`. Writes were probed on a null with that read
diffed after each command (Alert Level Low), and with a saved scene copy diffed
where there is no read.

| Command | Result |
| --- | --- |
| `LimitX` | TOGGLES the limit on that channel (shows in `limit_flags`). Same for Y Z H P B SX SY SZ. |
| `XLimits min max` | Stored only while the limit is ON; with it off nothing changes. Rotation is given in degrees and read in radians. |
| `XController n` | n = 0..5 is keyframes, targeting, align to velocity, IK, align to path, pole - the SDK codes. Not validated: 6 and 7 are stored too ("Same As Item" and "Spline", see "Motion path settings"). Worked on X, H and SY. |
| `XStiffness n` | Not readable. With the channel on IK the saved scene gained `XJointStiffness 50`; sent on keyframes, targeting, align to velocity, align to path or pole it was not kept. Once saved it stays in the file after the controller goes back to keyframes. |
| `PivotPosition x y z`, `PivotRotation h p b` | Read back and saved as sent (degrees). |
| `RecordMinPosition` etc. | Sets the minimum to the item's current value, the maximum is pushed up to match, and it switches the limit on for all three channels. Not wrapped. |
| `RecordPivotRotation` | Changed a pivot rotation of (10, 20, 30) to (20, 40, 60) with the item rotated (10, 20, 30); not understood, not wrapped. |
| `XTransform mult offset` | Read (`controllerTrans`) never changed and the saved scene never changed, on keyframes, targeting, align to velocity, IK, align to path or pole. Dead end so far. |
| `XFollow n` | No change in the read or the saved scene for 0-9, -1, "Y", "H", "Rotation.H", on X, Y, H and SX. Dead end so far. |
| `RecordRestPosition` | No change in the read. Not investigated further. |

Tools: `lw_get_motion_options`, `lw_set_channel_limits`,
`lw_set_channel_controller`, `lw_set_channel_stiffness`, `lw_set_pivot`. The
write tools read the item first (to toggle only when needed and to refuse
bad input before anything is sent), then read it back and return an error when
the read-back differs. They select the item by numeric id.

Not tried: Transform and Follow on a bone or with a real target, the axis
locks (no command found), `*Controller` with a target actually assigned. The
test null was deleted afterwards and Alert Level put back to Medium.


## Lens flares (ROADMAP4.md category 5, rest)

Flare settings have no reader, but `SaveSceneCopy` writes them as plain lines, so
each command was sent on its own and the scene copy diffed (Alert Level Low, the
default light, then a second point light). No command opened a dialog, including
the argument-less toggles.

Per light, in the light's block:

| Command | Line | Notes |
| --- | --- | --- |
| `LensFlare` | `LensFlare 0/1` | toggle (already `lw_set_light_flag`) |
| `SetFlareIntensity` / `FlareDissolve` | `FlareIntensity` / `FlareDissolve` | dissolve clamps to 1; kept when sent with the flare off |
| `FlareStreaksStarFilter n` | `FlareStarFilter n` + bit 4 of `LensFlareOptions` | 0 removes both; 1, 2, 5, 9, 13 stored |
| `FlareRingSize` / `FlareRingColor` | `FlareRingSize` / `FlareRingColor` | written only while the central ring is on; size clamps at 0 |
| `FlareStreaksRotation` | `FlareRotationAngle` | |
| `FlareStreaksIntensity` / `Density` / `Sharpness` | `FlareRandStreakInt` / `Dens` / `Sharp` | written only while random streaks is on |
| `FlareFadeNominalDistance` | `FlareNominalDistance` | ignored while fade-with-distance is off |
| `FlareAnamorphicDistortionAmount` | `FlareDistortFactor` | ignored while anamorphic distortion is off (1.77 appears when switched on) |

Bits (toggles), all confirmed by switching on and off again:

- `LensFlareOptions` (11 by default): 1 `FlareCentralGlow`, 2 `FlareCentralRing`,
  4 star filter chosen, 8 `FlareStreaksRandom`, 16 `FlareLensReflections`,
  32 `FlareRedOuterGlow`, 64 `FlareAnamorphicDistortion`,
  128 `FlareStreaksAnamorphic`, 256 `FlareStreaksOffScreen`,
  512 `FlareGlowBehindObject`.
- `LensFlareFade` (4 by default): 2 `FlareFadeWithDistance`,
  4 `FlareFadeOffScreen`, 8 `FlareFadeBehindObjects`, 16 `FlareFadeInFog`.

**Scene-wide**, written once after the last light (blank-line separated):

- `ReflectionElements 16` and 16 `ElementDefinition type position size r g b`
  lines, set by `FlareLensElementType/Position/Size/Color element ...` (element
  0-15; 16 ignored; type clamps to 8). They appear after the first element is
  edited.
- `PolygonalElementShape n`, set by `FlareLensElementShape`: 5, 6, 7, 8 are
  written; 0-4 and 12 leave no line (the default).
- `EnableLensFlares 0` and `GlobalFlareIntensity x`, written only when not the
  default (`EnableLensFlares`, `GlobalLensFlareIntensity`).

Mistake: with only one light in the scene, the element lines looked like part of
that light's block, and the first version of the tools took a light for the element
and shape commands. A second light showed one shared section; editing with either
light selected (one with reflections off) changed it. The tools now treat them as
scene settings.

Shipped: `lw_get_lens_flare`, `lw_set_lens_flare`, `lw_set_lens_flare_element`,
`lw_set_global_lens_flares`, each confirmed from a fresh scene copy, with two
lights checked for independence. Not wrapped: `FlareOptions` (opens the panel).
Not verified visually: the settings are confirmed in the scene file, not by a
render.


## Preferences (ROADMAP4.md category 14, rest)

The preference commands have no reader, but `SaveConfig 0 "<file>"` writes
Layout's live configuration as text (21 KB here, with `<name>.keys.cfg` and
`<name>.menus.cfg` beside it; type 0 was the first try and worked, no dialog). It
holds a plain line for each setting (`ImageCacheMaximum 4096`, `AutoSaveObj 0`,
`ProtectLegacyScenes 1`, and so on), so every command was checked by saving
before, sending, saving after, restoring and saving again. The files went to the
scratchpad only; the user's own `LW2019.1.5-64.CFG` was not touched. Alert Level
was Low. Live results:

| Command | Result |
| --- | --- |
| `ProtectLegacyScenes 0` / `1` | changed the config line, restored |
| `MTMeshEval 0` / `1` | changed the line, restored |
| `ImageCacheEnable 1` / `0` | changed the line; no dialog; the cache folder already existed |
| `ImageCacheMaximum n` | no change while the cache was off (1024, 2048, 8192, 1000), and the status bar said "This option only applies when the image caching system is enabled". With the cache on, 2048 and 512 were stored |
| `AutoSaveObj n`, `AutoSaveScene n` | with a value: stored as given (1, 2, 5, 7; 0 is Never). **Without an argument each opens an "Auto Save Objects On/Off" requester (a dropdown, OK, Cancel) that blocks Layout** |
| `DefaultKeyframe n` | no change at 1, 2, 3 or 5; no message seen |
| `UseCustomPaths 0` | no change in the config |
| `InitialKeyframePerScene 1` / `0` | no dialog; the setting is not in the config, so nothing to compare |
| `LoadConfig`, `ExportSceneInfo` | not sent (the first replaces the live preferences, the second writes a file) |

Shipped: `lw_get_preferences` and `lw_set_preference` (six settings, each confirmed
from a fresh config read; `image_cache_max` refuses while the cache is off) and
`lw_save_config`. The units of the autosave numbers are not known: the requester's
dropdown choices were not read. Everything was put back (autosave 0, cache off at
4096, legacy-scene protection 1, mesh evaluation 1) and the ring answered
throughout.

Mistake: I sent the bare `AutoSaveObj` first, expecting a toggle, and it opened a
requester; the script then failed because the config file never appeared. It
should have been asked about first. The tools since never send a bare form.


## Previews (ROADMAP4.md category 13)

Each command was sent on its own with the Cmd History panel and screenshots of
Layout (through computer use) as the reference, and the scene checked with
`SaveSceneCopy` diffs. Alert Level was Low. Live results:

| Command | Result |
| --- | --- |
| `PreviewFirstFrame n`, `PreviewLastFrame n`, `PreviewFrameStep n` | each wrote its own `Preview...` line near the top of the saved scene; the Make Preview requester showed the same values. Setting first frame 3 also moved `CurrentFrame` from 0 to 3. |
| `PreviewFrameRateScale n` | accepted and logged as typed; no scene change and no change in the playback panel (Rate stayed 30.0, "x 1") with 0.5, 1, 2 and 4 |
| `PreviewScaleLevel n` | accepted; no scene change. Not in the ROADMAP4 list for this category |
| `MakePreview` | opens a "Make Preview" requester (First Frame, Last Frame, Frame Step, Viewport, OK / Cancel). Nothing renders until a human clicks OK, then a non-modal "Preview Playback Controls" panel opens with an End Preview button |
| `PlayPreview` | with the playback panel open, no visible change. With nothing in memory (after End Preview) it opens a blocking Yes/No dialog, "There is no layout preview currently in memory. Do you want to make one now?", which Alert Level Low does not suppress |
| `FreePreview` | no visible effect with the panel open, and none with nothing in memory. End Preview does free the preview |
| `PreviewOptions` | opens a non-modal "Preview Options" panel (Rendering, Encoding, Interlacing, Make Preview Buffer, Display Format, Virtual Memory, Save File As, Screen Size, Choose Codec, image and animation file paths, OK / Cancel); it has no frame range or rate scale |
| `LoadPreview`, `SavePreview` | not sent. Both depend on the file paths in the Preview Options panel or a file requester, and no command sets those paths |

So only the range is wrapped (`lw_get_preview_range`, `lw_set_preview_range`).
It reads back through a saved scene copy and confirms each value. Nothing here ran
a whole preview unattended: MakePreview needs two human clicks. The ring kept
answering throughout, and no Layout crash was seen. The scene was left with the
range at 0, 120 and 1 and the current frame at 0.

Mistake: the first MakePreview looked like it opened the playback panel on its
own. The user had clicked OK on the requester without saying so; the second
MakePreview, with a screenshot taken straight away, showed the requester.


## Undo and Redo (ROADMAP4.md category 14)

`Undo` and `Redo` take no arguments and have no reader, so every result was
checked with a scene read. Alert Level was Low. Live results:

| Change sent through the Command Port | `Undo` | `Redo` |
| --- | --- | --- |
| `lw_offset_item` move (position 1 2 3, then 4 5 6) | position back to 0 0 0, ring still answering | position back, ring answering |
| `lw_create_null` | the null stays; the undo goes on to the next older step (it reverted an earlier move) | - |
| `lw_delete_item` | the item stays deleted; the ring stops answering | - |
| nothing of mine left on the stack | the ring stops answering | - |

So moves and keys are on Layout's undo stack and item adds and deletes are
not. When the stack holds nothing else, `Undo` undoes the ring being added as
a Master Plugin, which switches the read path off until the ring is added
again by hand (seen four times, every one of them with the stack empty of
anything of mine; it had to be re-added by hand each time). 

### Which edits are recorded (second round, one trial at a time)

Each trial: a sacrificial move of a null (known recorded), read the state, make
the edit, read again, one `Undo`, read again. If the edit was undone and the
move kept, the edit is on the stack; if the move was undone instead, it is not.
Each result was written to a file before the next trial. Alert Level was Low.

| Edit | On the undo stack? |
| --- | --- |
| move (`lw_offset_item`), keyframe (`lw_set_keyframe`) | yes |
| light intensity, camera zoom, scene last frame, object dissolve, object flag (`cast_shadow`), light shadow colour | no |
| render options, global render settings | no |
| parent, rename, clone | no |
| channel limits, pivot, plug-in apply | no |
| bone add, bone strength, bone flag, bone mode | no |
| compositing image slot | no |
| surface colour (`lw_set_surface`) | not recorded once; **crashed Layout** on the Undo when repeated |
| backdrop colour, selection, camera diaphragm sides, one light property | not judged: the edit left no change I could compare |
| node add (`lw_add_node`) | no (the first run crashed Layout, the rerun on a fresh scene did not; see below) |

Not on the stack means `Undo` skips the edit and takes the next older step, so it
reverts something else (here the earlier move). Redo brought it back each time,
and the ring stayed alive after every one of those undos.

**The crashes.** Layout died twice, both times inside a batch of undo trials: an
access violation, write to address 0x18 at `python27.dll+0xae5da`, with the stack
running through `_pcore.pyd` and `pcore_adapter.dll` into `Layout.exe` (the path of a
Python plug-in callback, i.e. the ring). The first was in a batch whose output was
lost, so its edit is unknown. The second came on the node-add trial, about 30 trials
into one scene. I first took that for a node-edit crash and added a guard to
`lw_undo`; rerunning the same node-add trial on a fresh scene did not crash, so
that was wrong and the guard was removed. What is left is: the crash needs
something that builds up over a long run (many undo/redo cycles, or the trial right
before it, a surface edit with an Undo and Redo), and the exact trigger is not found.
Save the scene before undoing anything but a move.

A third crash (same address, same stack) came on a scene that had already been
through the surface trial once, and a fourth reproduced it on a fresh scene with
every step logged, a ping between each and nothing else in the way: `lw_create_null`,
a move, `lw_load_object`, `lw_set_surface` (colour red, ping fine), then one `Undo`.
Layout died on the `Undo`. So an Undo straight after `lw_set_surface` crashes
Layout (it did not every time: the first surface trial on the earlier scene came
back "not recorded" with the ring alive).

`lw_set_surface` is one of the edits the ring makes through the LightWave SDK
(`LWSurfaceFuncs.setFlt`) rather than the Command Port, and so are the node-graph
tools (`LWNodeEditorFuncs`), the other place a crash was seen. The Command Port
edits (properties, parenting, bones, and so on) were all undone or skipped without a
crash. The crash is inside the ring's Python callback, so my reading is that Undo
touches state the ring's call left behind, but that is a guess.

`lw_undo` and `lw_redo` refused after such an edit until Jan 1 2027; see the next part.

### The crash was not the undo (Jan 1 2027)

Every crash above whose edits are known had `lw_set_surface` shortly before it. Its old call, `setFlt` from
the ring, crashes Layout by itself within about a second with this same fault
("lw_set_surface without the crash"), and is gone. So the undo was most likely only what
came next. It is not the viewport crash either ("Crashes after loading a node graph"): the fault is elsewhere.

One Undo, then one Redo, after each edit, on a small plate with a tile set:

| Edit | Undos without a crash |
|---|---|
| the real tools, textured view: surface, node add and remove, picture | 20 |
| the same sent through the ring as before, plain shaded view | 13 |
| the steps that used to crash: null, move, load an object, `lw_set_surface`, Undo at once | 9 |
| animated node input, its keys, and removing it | 4 |
| five moves and surface changes, then five Undos and five Redos without a pause | 10 |
| projected picture on a light and off; key on a light setting; `lw_set_curve` | 5 |

None of these edits is on the stack: the move before it was undone and the edit stayed.
Except after `lw_set_curve`, where one Undo changed neither the curve nor the move, so that
tool leaves a step of its own. The refusal and its `force` option are removed.

Not tried: a big scene, or hundreds of undos in one session.


## Item creation and naming (ROADMAP4.md category 2, first half)

Done on the default scene (Light, Camera), checking each result with the
Layout reads (`lw_get_scene_info`, `lw_get_light_info`, `lw_get_hierarchy`)
instead of Cmd History, since the scene itself answers.

- **Create.** `AddCamera`, `AddPointLight`, `AddDistantLight`,
  `AddSpotlight`, `AddLinearLight`, `AddAreaLight` and `AddNull` all work
  with a name argument. The light types read back as Distant 0, Point 1,
  Spot 2, Linear 3, Area 4. A name with spaces works as typed.
- **Name clashes.** A second `Null_A` turned both into `Null_A (1)` and
  `Null_A (2)`. Renaming a light onto an existing light's name did the
  same. An object and a light can share a name with no renaming (a null
  and a light were both `Live_Key`), so names are unique per kind.
- **Rename.** `SelectItem <numeric id>` then `Rename <name>` renamed a
  null, a light, a camera and a bone (bone ID `40000004` from
  `lw_get_hierarchy`).
- **Light type.** The bare `DistantLight`/`PointLight`/`Spotlight`/
  `LinearLight`/`AreaLight` act on the selected light. One light cycled
  through all five and the type read back correctly each time. The stub
  has them bare and that is right.
- **Clone.** `Clone 2` on a null made two clones and all three were
  suffixed (1)/(2)/(3). `Clone 1` on `Null_A (1)` added `Null_A (3)`
  without touching the original.
- **`AddLight(type_name, name)`.** Sent with "Point" it popped a "Plug-in
  Missing" dialog (Layout blocked until dismissed, the Ring listener timed
  out meanwhile) and still created a light, of type -1. It takes a light
  plug-in's name. Not wrapped.

A bug in the first version of the tools: the new-name diff compared name
lists, so a new null named like an existing light showed as "nothing
created". It now counts occurrences; found by running the tool live, and
covered by a unit test.

Tools: `lw_add_item`, `lw_clone_item`, `lw_rename_item`,
`lw_set_light_type`. Mirror, replace and layer renames came later: see
"Mirroring, replacing and layer names".


## Selection and deleting (ROADMAP4.md category 2, second half)

Tested on a throwaway scene, reading results back with `lw_get_selection`,
`lw_get_scene_info` and `lw_get_hierarchy`. The user dismissed each dialog
and read out its text.

**Selection.**
- Selection is per kind. A current object, light and camera can all be
  selected at once; selecting an object leaves the light and camera alone.
- `SelectByName` works on objects, lights and cameras. A name that doesn't
  exist changes nothing and shows no dialog. `SelectByPartialName` picks the
  first match only.
- `SelectAllObjects`/`SelectAllLights`/`SelectAllCameras` add to the
  selection, and a leftover multi-selection survived a following
  `SelectByName` (my first round of results was muddied by that; `SelectItem
  <id>` or a relative command clears it).
- `SelectParent`, `SelectChild`, `NextSibling`, `PreviousSibling` replace the
  selection with the related object; `NextSibling` on the last sibling stays
  put. `NextItem`/`PreviousItem`/`FirstItem`/`LastItem` walk the scene order.
- `SelectAllBones` with no bones popped "There are no bones in the current
  object". I first wrote that it raised no error, which was wrong: I couldn't
  see the dialog and Layout still answered reads. The user reported it.
  Bones don't appear in the selection read.

**Deleting.**
- `ClearSelected` is the delete: it removes the item selected by
  `SelectItem <id>` (object, light, camera or bone), and shows a
  confirmation dialog the first time (the user's answer deleted it). It
  acts on that one item, not on the rest of a multi-selection.
- With `AutoConfirm 1` there is no dialog and the delete goes through.
- Deleting a parent also deleted its child. Deleting a bone removed just
  that bone.
- Deleting the only light popped "There must be at least one light in the
  scene." (an error alert, not a question: `AutoConfirm` didn't answer it,
  the commands sent afterwards waited behind it, and everything ran once it
  was dismissed). The only camera gives the same with "camera". The tool
  checks the hierarchy first and refuses.
- `ClearAllObjects` removed every object. `ClearAllLights`/`ClearAllCameras`
  removed every extra and kept the first light and camera.
- `ClearAllBones` removed only the current object's bones: with two objects
  holding one bone each, the other object's bone stayed.
- `AddBone` twice on one object gave IDs `40000002` and `40010002`, so a
  bone's ID changes with its position in the object's chain.

Tools: `lw_select`, `lw_delete_item`, `lw_clear_items`. `lw_delete_item`
and `lw_clear_items` report what disappeared by comparing the hierarchy
before and after. Not done: `EnableFromSelection`/`DisableFromSelection`
(take an item ID, meaning unknown), `ClearSelected` on several selected
items at once, and per-item state (lock, visibility, active).


## Animation and motion, part 1: time and keys (ROADMAP4.md category 3)

New read first: `lw_get_scene_timing`, from `LWSceneInfo`'s plain
attributes `frameStart`, `frameEnd`, `frameStep`, `framesPerSecond`
(lwrender.h) plus the live playhead from `LWTimeInfo`. It's what the
commands below were checked against.

- **Transport.** `GoToFrame`, `GoToFirstFrame`, `GoToLastFrame`,
  `NextFrame`, `PreviousFrame` all moved the playhead as expected.
  `NextFrame` moved one frame with the Step field at 2. `NextKey` and
  `PreviousKey` follow the current item's keys and wrap: keys at 0 and 30,
  `NextKey` went 0 -> 30 -> 0, `PreviousKey` from 0 went to 30.
- **Timing settings.** `FramesPerSecond`, `FirstFrame`, `LastFrame` and
  `FrameStep` each took effect at once and read back. Changing the frame
  rate (30 -> 24 -> 30) left the playhead's frame number alone.
  `FrameStep` is the Step field only. Not tried: `FractionalFrames`,
  `DefaultSceneLength`, `DefaultStartFrame` (preferences for new scenes,
  nothing to read them back with).
- **`DeleteKey` takes seconds.** On a null keyed at frames 0 and 30, with a
  scene-end key at 30 s (frame 900): `DeleteKey 30` removed the frame-900
  key, and `DeleteKey 1.0` then removed the frame-30 key. `lw_delete_key`
  converts frames to seconds with the scene rate; frame 20 at 30 fps is
  0.6666666666666666, and that matched the stored key exactly. A frame with
  no key does nothing.
- **`AutoKey`.** `AutoKey 0` then `Position 3 0 0` at frame 15 made no key;
  `AutoKey 1` then `Position 4 0 0` at frame 20 made one (value 4). It's the
  checkbox beside Create Key. It can't be read back; Layout starts with it
  on.

Tools: `lw_get_scene_timing`, `lw_go_to_frame`, `lw_set_scene_timing`
(refuses a backwards range before sending, and orders the sends so the
range never goes backwards in between), `lw_delete_key`, `lw_set_auto_key`.


## Animation and motion, part 2: a CreateKey bug, and transforms

**`CreateKey` takes seconds, and `lw_set_keyframe` gave it frames.** Found
while checking what `lw_get_channels` showed on a null keyed at frames 0
and 20. With Auto Key off (so only `CreateKey` can make keys), a null at
frame 30 with `Position 5 0 0`:

- `CreateKey 30` -> a key at frame 900 (30 s), value 5.
- `CreateKey 1.0` -> the key at frame 30.

So every earlier `lw_set_keyframe(frame=N)` left a stray key on every
channel at N seconds (frame 900 for N = 30 at 30 fps), and the frame-30 key
people saw came from Auto Key, which only keys channels that changed. That
also explains the old "Rotation/Scale only get the end-frame key" note
(CreateKey keyed all nine channels at 30 s; Auto Key keyed Position only at
frame 30). The earlier explanation - LightWave bookending the scene range -
was wrong. With Auto Key off, `lw_set_keyframe` would have made no key at
the intended frame at all.

Fixed: `lw_set_keyframe` converts the frame to seconds with the scene's
frame rate, selects by numeric ID instead of name, and pauses briefly
between its one-way commands. The passages that gave the old explanation
(ROADMAP2.md, USAGE.md, `lw_get_channels`' docstring, and one bullet above)
were corrected. No existing test covered it.

**Transforms.** `Position`, `Rotation`, `Scale` and the relative
`AddPosition`, `AddRotation`, `AddScale` all worked, checked against
`lw_get_transform` (rotation in degrees on write, radians on read).
`AddScale 1 1 1` after `Scale 2 2 2` gave 3, so it adds, it doesn't
multiply. Two things worth knowing:

- With Auto Key off, a transform you set is a temporary value: it read back
  right away, but was gone after moving the playhead and back, and a
  `SaveMotion` taken then held zeros. Setting a transform only sticks if
  Auto Key is on or a key is created.
- Parent in Place is ON in this install's Preferences (Gen tab), so
  `ParentItem` rewrote the child's local rotation and scale to keep it in
  place: a child at rotation 0 / scale 1 came out at about (1.5, -28.9,
  -32.0) degrees and 0.33. `lw_set_parent` therefore changes the child's
  local transform. `ParentInPlace` is a bare toggle with no read.
- `PositionItemWorld(state)` made no visible difference (a child's local
  position stayed 0 with state 1). Its meaning is unknown and needs Cmd
  History from the UI. `PositionItem`/`RotationItem`/`ScaleItem(itemid)`
  weren't tried for the same reason.

**Motion files.** `SaveMotion <path>` on a keyed null wrote an LWMO file
(948 bytes, nine `Envelope` channels with their keys); `LoadMotion <path>`
on a fresh null gave it the same keys (frames 0 and 30, values 0 and 5).
An unkeyed null's saved motion holds zeros, which is how the Auto Key
finding above showed up.

**Relative moves.** `lw_offset_item` adds an amount and creates a key at the
playhead. On `H_Null` (keys 0 -> 0, 30 -> 5) an offset of +1 at frame 15
keyed 3.5 there (the evaluated 2.5 plus 1) and 10 degrees of heading.

Tools: `lw_offset_item`, `lw_save_motion`, `lw_load_motion`, and the fixed
`lw_set_keyframe`. Not done from the category: `SetTCB` (the key read has no
tension/continuity/bias), `AddEnvelope`/`RemoveEnvelope` (channel names
unknown, want Cmd History), the absolute/world position commands, pivots,
paths (`SplineItem` etc.), per-channel limits and IK, `FractionalFrames`.


## Object properties (ROADMAP4.md category 4)

**Read.** `lw_get_object_properties`, from `LWObjectInfo` (lwrender.h): every
getter worked on the first try with no errors (shadowOpts, flags, dissolve,
fog, maxDissolveDistance, bumpDistance/bumpOrder, dispMapOrder, subdivOrder,
shadowoffsetdistance, edgeOpts, edgeZScale, shrinkEdgesNominalDistance,
polygonSize, getAlphaValue, matteColor/edgeColor, thickness(type),
patchLevel, metaballRes). The out-parameter ones return plain tuples:
`patchLevel` -> (display, render), `metaballRes` -> (display, render),
colours -> a vector.

**Method.** Each command was sent on its own and the properties re-read and
diffed against the previous read. Alert Level was set to Low so a warning
couldn't block, and any command with no change was retried at Medium with
the user reading out the dialog.

**Worked, with their units.**
- `ObjectDissolve 0.5` -> dissolve 0.5 (a fraction), `FogLevel 0.5` -> 0.5.
- `BumpDisplacementDistance`, `ShadowOffset`, `MaxDissolveDistance`,
  `ShrinkEdgesNominalDistance`: plain numbers, read back exactly.
- `ParticleThickness 3` -> particle head 3. `LineThickness 4` -> line,
  particle head AND particle tail all 4.
- `PolygonEdgeThickness 1 2 3 4 5 6 7` -> unshared 2, crease 3, surface 4,
  other 5, patch 6, intersection 7 (silhouette was already 1).
- `PolygonEdgeFlags 5` -> silhouette and crease: a bitmask on bits 0-6.
- `PolygonEdgeZScale` is 0-1: 0.5 and 0.25 took, 1.5 and 2 left it at 1
  (Cmd History logged the clamped `PolygonEdgeZScale 1`).
- `SubPatchLevel 4 5` -> (4, 5), `MetaballResolution 8 9` -> (8, 9).
- `MatteColor`, `PolygonEdgeColor`: [r, g, b], read back.
- Ten argument-less toggles, each flipping its flag every time: MatteObject,
  DistanceDissolve, CastShadow, ReceiveShadow, SelfShadow, BumpDisplacement,
  ShrinkEdgesWithDistance, and the four earlier ones (UnseenByCamera,
  UnseenByRays, UnseenByRadiosity, UnaffectedByFog), which now have a read.
  New objects start with all three shadow options on, everything else off.

**Preconditions** (each popped or showed a warning when missing): MatteColor
needs the matte on; MaxDissolveDistance needs distance dissolve;
ShrinkEdgesNominalDistance needs shrink edges; PolygonEdgeColor and
PolygonEdgeZScale need an edge option on ("This option only applies when
one or more polygon edge options are turned on.").
`MorphSurfaces` and `MorphMTSE` need a morph target and a Morph Amount other
than 0%: the dialog "This option only applies when Morph Amount is not 0%."
came up for both. With `lw_set_morph` target + amount 0.5 set, both toggled
their flag normally.

**No visible effect at any value tried:** `BumpDisplacementOrder` and
`DisplacementMapOrder` (0-3, with bump on; Cmd History didn't even log
them), `SubdivisionOrder` (0-3 and bare; it was logged without an argument),
`PolygonSize` (0.5, 2, 5). `ShadeEdges` toggles (logged each time) but
nothing in the read changes. `SubPatchUV` is "Unknown command" in
2019.1.5, like `EnableRadiosity1`. `AddPartigon`, `CalculateAllNormals`,
`RenderLines`, `RenderInstances` were not tried.

**Two mistakes of mine, both caught by the user's screenshots.**
- A sweep that ran while a Morph dialog was still open showed "no change"
  for everything: Layout was blocked behind the dialog, so none of it ran.
  Rerun with nothing open, `PolygonEdgeZScale` did work. A "no change" read
  means nothing if a dialog may be up.
- The first `lw_set_object_properties` sent `PolygonEdgeZScale` before
  `PolygonEdgeFlags` in one call, which raised the edge warning and blocked
  Layout at Medium, so every later step in that run did nothing (and its
  queued toggles then ran after the dialog was dismissed). The tool now sends
  the edge flags first. It also sends `LineThickness` before
  `ParticleThickness`, so a separate particle value sticks.
- Correction to the dialog notes above: at Low, Alert Level does not hide
  an error, it shows it in the red status bar instead.

Tools: `lw_get_object_properties`, `lw_set_object_properties`,
`lw_set_object_flag`. They refuse settings whose precondition is off, so
LightWave never raises the warning.


## Light properties (ROADMAP4.md category 5)

**Read.** `lw_get_light_properties`, from `LWLightInfo` (lwrender.h): type,
shadowType, flags, intensity, range, falloff, quality, shadowColor,
shadMapSize/Angle/Fuzz, coneAngles, nodesEnabled, volumetric samples and
intensity, projImage. Every getter worked first try. `coneAngles` returns
(radius, edge) in radians (a default spotlight: 30 and 5 degrees =
0.5236 and 0.0873). The two flags ROADMAP2 called unreadable,
`LWLFL_VISIBLE_TO_CAMERA` and `LWLFL_CAST_SHADOWS`, are in the flag word.

**Worked, each checked by diffing the read.**
- `ShadowType 0` -> off, `1` -> raytrace; `2` (shadow map) no change.
- `ShadowColor r g b`; `LightEdgeAngle 10` -> edge 0.1745 rad (degrees);
  `LightConeAngle 40` -> 0.698 rad (degrees).
- Eight argument-less toggles, each flipping its flag every time on all four
  light types: AffectDiffuse (no_diffuse), AffectSpecular (no_specular),
  AffectOpenGL (no_opengl) - these invert - and VolumetricLighting,
  LightVisibleToCamera, LightCastsShadows, LensFlare, LightUseNodes.
  `LensFlare` is the lens flare toggle; `LightLensFlare` does nothing.

**No readable effect:** `ShadowMapSize`, `ShadowMapFuzziness`,
`ShadowMapAngle`, `ShadowMapFitCone`, `CacheShadowMap` (shadow maps are
deprecated; type 2 doesn't take), `ShadowExclusion` (probably a panel),
`LightSamples` (4, 8, 1 on area, point and spot; the read's `quality`
never moved), `EnableLensFlares`, `SetFlareIntensity`.
**Unknown command in 2019.1.5:** `DoubleSidedAreaLights` and
`AffectCaustics`, although the stub defines the first and the SDK has a
`no_caustics` flag. Not tried: the buffer-group commands, `SaveLight`,
`FlareOptions`. Light nodes came later: "Light nodes and projected pictures".

**Mistake of mine, caught by the user.** I ran the point-light toggles while
the `AffectCaustics` dialog was still open (its message was the second of
two queued dialogs, and I'd only heard about the first). Layout was blocked,
so every toggle read "no change", which looked like point lights ignoring
them. Rerun with nothing open, all eight flip on point lights too. The
same rule as before: a "no change" read means nothing if a dialog may be up.

Tools: `lw_get_light_properties`, `lw_set_light_properties` (edge angle only
for spotlights), `lw_set_light_flag`. The last one makes
`LightVisibleToCamera`/`LightCastsShadows` settable to a known state, which
`lw_set_light` could not do.


## Camera properties (ROADMAP4.md category 6)

**Read.** `lw_get_camera_properties`, from `LWCameraInfo` (lwrender.h): zoom,
focal length and distance, f-stop, blur length, flags, resolution, pixel
aspect, film size, field of view, eye separation, region limits, motion blur
mode and passes, field rendering, noise sampler, antialiasing, oversampling,
diaphragm [sides, rotation in radians], convergence, shutter. Every getter
worked first try on the default camera.

**Worked, each checked by diffing the read.**
- Toggles: `DepthOfField`, `ParticleBlur`, `Stereoscopic` flip their flag every
  time; `UseConvergencePoint` flips `using_convergence_point` once stereo is on.
- Arguments: `FocalDistance`, `DiaphragmSides`, `DiaphragmRotation` (degrees),
  `PixelAspect`, `FilmHeight` (also rescales film size and focal length),
  `BlurLength`, `MotionBlurSubFrames` (and `MotionBlurPasses <n>`, same field),
  `Antialiasing`, `Oversampling`, `FieldRendering` 0/1/2, `EyeSeparation`,
  `ConvergencePoint`, `ConvergenceToeIn`, `ResolutionPreset` (0 640x480, 1
  800x600, 2 1024x768), `ResolutionMultiplier` (2 doubles, 1 restores),
  `LimitedRegion` 0/1/2 (2 = no borders), `MotionBlur` 0 off / non-zero reads
  as mode 3.
- `RegionPosition left top width height` reads back as
  [left, top, left+width-1, top+height-1], but only while Limited Region is on.
- Overscan: `OverscanMode 1` then `OverscanSize w h` adds w pixels each side
  horizontally and h vertically (40, 20 turned 800x600 into 880x640, and the
  film width rescaled). `OverscanSize 0 0` removes it. `OverscanMode 0` alone
  does not update the read until the next `FrameSize`, and `OverscanSize` is
  ignored while the mode is off. The resolution read includes the overscan.

**Preconditions, found by running every command with each switch off, then
on (all at Alert Level Low).** Without these LightWave pops a modal dialog:
- depth of field: `FocalDistance`, `DiaphragmSides`, `DiaphragmRotation`,
  `LensFStop`;
- particle blur or motion blur: `BlurLength`, `ShutterOpen`;
- stereo: `EyeSeparation`; stereo plus use-convergence-point: `ConvergencePoint`,
  `ConvergenceToeIn`; stereo: `UseConvergencePoint`;
- limited region: `RegionPosition`.
Always applied: `PixelAspect`, `FilmHeight`, `MotionBlurSubFrames`,
`Antialiasing`, `Oversampling`, `FieldRendering`, `ResolutionPreset`,
`ResolutionMultiplier`.

**No readable effect:** `NoiseSampler` (1, 2, 3), `EnhancedAA`, `SoftFilter`,
`StereoTrackedEye`, `OverscanMode` on its own. Not tried: the render-global
anti-aliasing commands (`MinAntialiasing`, `MaxAntialiasing`, ...), which
belong to category 7.

**Mistakes of mine, both the same lesson as before.** First, the stub defines
`MotionBlurPasses` with no argument, so I sent it bare; it opens a numeric
requester ("$5377", showing 20), which blocked Layout, so the whole first
value sweep read "no change". The user spotted the requester in a screenshot.
Second, I ran `lw_set_camera_properties` at Alert Level Medium with depth of
field and motion blur off, and the first version didn't check preconditions;
about nine dialogs queued up and the user had to click each. The tool now
reads the camera first and refuses a value whose precondition is off.

Tools: `lw_get_camera_properties`, `lw_set_camera_properties`,
`lw_set_camera_flag` (see their docstrings).


## Global render settings (ROADMAP4.md category 7)

**Read.** `lw_get_render_globals`: the whole `LWSceneInfo.renderOpts` word as
32 named bits (lwrender.h), plus `lightsamples`, `lightthreshold`, `raycutoff`,
the dynamic range, Z min/max, `pixelFilterForceMT`, mip-map multiplier,
caustics and radiosity values, lens flare values, and `LWBackdropInfo` (type,
colours, squeeze). Everything read first try. The backdrop colours come back
from this binding as the zenith in three loose floats followed by the sky,
ground and nadir as triples; the ring names them. Confirmed by setting four
distinct colours with `lw_set_backdrop` and reading them back (and then
restoring the defaults).

**Worked, each checked by diffing the read.**
- Values: `RayCutoff`, `LightSamples`, `ZBufferMinimum`, `ZBufferMaximum`,
  `LimitDynamicRangeMin`, `LimitDynamicRangeMax`. The dynamic-range and Z
  values apply with their on/off switch off, so there is no precondition.
- Toggles that ignore any argument (sending the same argument twice flipped
  twice): `RayTraceTransparency`, `RayTraceOcclusion`, `LimitDynamicRange`.
- Set by a 0/1 argument (idempotent): `UseZMinimumMaximum` (the stub declares
  no argument), `DepthBufferAA` (bit 13), `PixelFiltersMT`.
- `SkySqueezeColor n` and `GroundSqueezeColor n` set the backdrop's sky and
  ground squeeze; extra arguments are ignored. Despite the stub (r, g, b)
  they are one number.

**No readable effect:** `AmbientOcclusionShadows`/`AmbientOcclusionRange`
(also with raytrace occlusion on), `CacheRadiosity` (bare, and with 1/0),
`DitherIntensity`, `DefaultDitherIntensity`, `HDRFilter`, `EnableMipMapping`
(the mip-map multiplier did not move), `UseBackgroundColor`,
`BackgroundColor` (the flat backdrop colour has no field in
`LWBackdropInfo`). `ImageProcessing` was not tried: it very likely opens the
Image Processing panel.

Tools: `lw_get_render_globals`, `lw_set_global_render_settings`,
`lw_set_render_flag`. One sweep note: a stub with no arguments does not mean
a command ignores arguments (`UseZMinimumMaximum`, `PixelFiltersMT`,
`DepthBufferAA`), nor that a command taking arguments is a setter
(`RayTraceOcclusion`), so each was tried both ways.

## Scene and object file I/O (ROADMAP4.md category 8)

Everything here was checked against the file on disk (the MCP server and
Layout run on the same machine; the tools use `_host_is_local()` and say so
when they can't check). A write is "confirmed" when the file appears with a
new modification time and a valid header (`FORM` for LWO, text for OBJ and
LWS).

**Worked.**
- `SaveSceneCopy <file>`: saves a copy, the current scene filename does not
  change. `SaveSceneCopy` with no argument opens a picker, so the argument is
  always sent.
- The old-format variants `SaveLWSC40`, `SaveLWSC56`, `SaveLWSC60`,
  `SaveLWSC92`, `SaveLWSC95` (`lw_save_scene_legacy`, versions 4.0, 5.6,
  6.0, 9.2, 9.5) wrote files with the matching header version.
- `SaveScene`: with a named scene it asks to overwrite; the tool sends
  `AutoConfirm 1` first and restores `AutoConfirm 0`. An unnamed scene opens a
  save picker, so the tool refuses.
- `RevertScene` reloads from disk. For a scene outside the Content Directory
  Layout opens "Change Content Directory", so the tool refuses that case;
  it also needs `confirm=True`.
- Object exports, by item id: `SaveObjectCopy <id> <file>`,
  `ExportLWO2`, `SaveTransformed` (LWO) and `SaveWavefrontObj`,
  `SaveTransformedWavefrontObj` (OBJ). Each wrote a valid file.
  OBJ paths with spaces fail (the command splits on spaces, so the tool
  refuses them); LWO paths with spaces work. Quoting the OBJ path does not
  help: nothing is written.
- OBJ options: `OBJExportScale <n>` (2 doubled every coordinate, 1 restored
  them; the stub declares no argument so it is sent with `_send_command`, not
  as a method call). The 11 `OBJ*` toggles take no argument and cannot be
  read back; flipping `OBJWriteNormals` removed the `vn` lines and flipping
  it again restored them. `OBJMergePoints` merged 16 vertices to 15 and 32
  normals to 6, and `OBJOneLayer` changed which layer was exported. The rest
  changed nothing for the two-layer test object, which does not prove they do
  nothing for other objects.

**Dead ends and limits.**
- `LoadFromScene` opens a panel. `LoadElementsFromScene` opened a file picker
  when given an item name; with a number it works ("Loading items from another
  scene").
- `SaveFrozenLwo` and `SaveFrozenWavefrontObj` wrote empty meshes, so they
  are not offered (and `SaveFrozenLwo <file>` without an id opens a picker).
- `SaveAllObjects` shows an "Are you sure" dialog that blocks Layout, so it
  is not wrapped.
- `OBJOptions` (a panel, most likely) was not tried. `LoadAudio` and
  `ClearAudio`: see "Sound on the timeline".

**Mistakes made while finding this out (so they are not repeated).** Several
probes were sent blind and opened dialogs that blocked Layout: a bare
`SaveScene` (overwrite prompt), `RevertScene` outside the Content Directory,
`LoadFromScene`, `LoadElementsFromScene`, `SaveFrozenLwo <file>` and
`SaveAllObjects`. The user cancelled each. The first version of
`lw_export_object` also accepted a light: the object-properties read answers
for lights, so the tool sent `SaveObjectCopy` with a light selected and
Layout showed "The dialog only applies when editing objects". The tool now
resolves the id and refuses anything whose id does not start with `1`
(confirmed live: "Light is not an object"). `lw_set_obj_export_scale` was
first written as a method call and failed on the stub's signature before it
was found; the docstring claim was only made true after the live scale test.

Tools: `lw_save_scene_copy`, `lw_save_scene_legacy`, `lw_save_scene`,
`lw_revert_scene`, `lw_export_object`, `lw_set_obj_export_scale`,
`lw_toggle_obj_export_option`. `lw_load_object`, `lw_save_scene_as` and
`lw_save_object` are unchanged.

## Plug-ins and servers (ROADMAP4.md category 9)

**Read.** Two ring handlers. `get_item_servers <item>` uses
`LWItemInfo.server(item, class, index)` and `serverFlags` (1-based index;
the loop runs until it returns None) for the item classes
(DisplacementHandler, ItemMotionHandler, CustomObjHandler,
ObjReplacementHandler), and with an empty item uses `LWITEM_NULL` for the
scene-wide classes (ImageFilterHandler, PixelFilterHandler, VolumetricHandler,
EnvironmentHandler, MasterHandler, LayoutGeneric). `list_plugins <class>` uses
`LWServerInfo.list` and `.path`. Built-in mesh deformers show up in an
object's DisplacementHandler list (`_Morphing`, `_Bones`, `_Subdivision`,
`_NodalDisplacement`, `_SurfaceDisplacement`, `_DisplacementMap`, several
flagged disabled).

**Class names.** The SDK names are the ones in the header, not the labels in
the UI: `MotionHandler`, `ImageFilter`, `PixelFilter` and `ShaderHandler`
return nothing; `ItemMotionHandler`, `ImageFilterHandler` and
`PixelFilterHandler` work. Registered counts at the time: 40 displacement, 48
item motion, 38 image filter, 3 pixel filter, 3 volumetric, 6 environment, 32
master, 330 generic.

**Worked, each checked by reading the plug-in list (and the saved scene where
the list can't show it).** All of these with alert level Low, no dialog ever
appeared.
- `ApplyServerByItemID <id> <class> <name>` for all four item classes
  (LW_Oscillator, LW_Jolt, LW_Deform::Bend, FX_Gravity, LW_PyRandomNumber);
  `ApplyServer <class> <name>` for ImageFilterHandler (LW_PyNegative),
  PixelFilterHandler (Tonemap), VolumetricHandler (LW_GroundFog) and
  EnvironmentHandler (LW_TextureEnvironment). It appends at the end.
- `RemoveServerByItemID`, `RemoveServer` (by 1-based index; removing past
  the end does nothing).
- `EnableServerByItemID <id> <class> <index> 0|1` and `EnableServer
  <class> <index> 0|1` toggle the `disabled` flag.
- `ReorderServerByItemID <id> <class> <index> <position>` and
  `PositionServerByItemID <id> <class> <name> <position>`.
- `SetServerDescriptionByItemID <id> <class> <index> <words...>`: no read
  path, but a saved scene shows `PluginUserDescLn wobbly` and
  `PluginUserDescLn my note`, so multi-word text works.
- `ActivateMasterUnique <name>` and `ActivateMaster <name>` add the master
  to the Master Plugins list (read from the MasterHandler list); neither
  added `CameraSelector` twice. `RemoveMaster <name>` removes it.
- `AddPlugins <file>` registers a file in the running Layout with no
  restart (a test Python generic plug-in appeared in the LayoutGeneric list
  within a second), also with spaces in the path. There is no command to
  unregister it. `FlushUnusedPlugins` did not unregister it either.

**Dead ends and limits.**
- `SaveServerDataByItemID` and `LoadServerDataByItemID`: tried with and
  without the optional format word, on a motion and a displacement plug-in:
  no file, no dialog. Not wrapped.
- `EditServer` opens the plug-in's own panel by design, and `Generics` very
  likely opens the Generic Plugins panel; neither was tried or wrapped.
- The first read of the scene-wide classes used the first object as the
  item and came back empty even though the filters were in the scene file;
  `LWITEM_NULL` works.
- Plug-ins whose apply would need user input were not seen, but only a
  handful of plug-ins were tried.

**Mistakes made while finding this out.** The first class list used the
wrong SDK names (see above) and returned nothing for three classes. One probe
script died on a transient read error after applying two filters, so they
stayed in the scene until a follow-up script removed them. The three test
plug-ins (`LW_MCP_AddTest`, `...2`, `...3`) stay registered in the running
Layout until it restarts.

Tools: see USAGE.md. Writes refuse bad class/item combinations, unregistered
or space-containing names, the built-in `_` deformers, and anything starting
`LW_MCP` in `lw_remove_master`.

## Render saving (ROADMAP4.md category 1, second pass)

Each command was sent with arguments and read back from a saved scene copy,
a saved config and the buffer list, diffing before and after.

| Command | Result |
| --- | --- |
| `MultilayerEnabled`, `MultilayerUseOutputPath` | change `MultiLayerEnabled`, `MultiLayerUseOutputPath` in the scene |
| `MultilayerPath`, `MultilayerFilename` | change the matching scene lines; spaces are fine |
| `UnPreMultiplyAlpha 1` / `0` | adds / removes an `AlphaMode 1` scene line |
| `AddCustomBuffer`, `RemoveCustomBuffer` | the buffer appears / disappears in the list and the scene |
| `SaveAnimationName`, `SaveAnimationServer` | written to the scene (`SaveAnimationName`, an `AnimationSaver` block) |
| `SaveAnimation`, `SaveRGB`, `SaveAlpha` | no change |
| `SaveRGBPrefix`, `SaveAlphaPrefix`, `SaveRGBServer`, `SaveAlphaServer` | no change |
| `SaveRenderSettings` | no file, no dialog, no Cmd History entry, in four argument forms (works after all: "Render settings files, presets and buffer sets") |

- A two-frame render with Multi-Layer on wrote `mcpmulti_###_000.exr` and
  `_001.exr` to the chosen folder. So the filename is a prefix: the frame
  number is added, and `###` stays as text.
- That render produced no animation file, although an animation name and
  saver were set. `SaveAnimation 1` changes nothing, so animation output is
  not wrapped.
- Adding an existing name, adding a built-in name, and removing a built-in
  (`Alpha`, `Depth`) or missing buffer all do nothing.
- A render with Auto Frame Advance on stopped at "Auto Frame Advance is on.
  Turn off render display?" (Yes/No) before rendering, at Alert Level Low.
  The render status tool could not say so, because the render monitor was
  not the active render display.
- `RenderSelected`, the render presets and the buffer sets came later: "Rendering
  selected objects" and "Render settings files, presets and buffer sets".
  Not checked: the effect of `UnPreMultiplyAlpha` or `UseOutputPath` on
  rendered files, and whether a custom buffer receives image data.

Tools: `lw_get_scene_output`, `lw_set_scene_output`, `lw_add_custom_buffer`,
`lw_remove_custom_buffer`.


## Animation curves (ROADMAP4.md category 3, second pass)

No command reads a key, and the ring has no envelope reader, so both tools go
through the motion file: `SaveMotion`, edit, `LoadMotion`. All checked live.

**The file** (`LWMO`, version 3, CRLF): `NumChannels` 9 for objects and lights
(X Y Z H P B SX SY SZ) and 6 for cameras (no scale). Each channel holds
`Key value time_seconds shape p1 p2 p3 p4 p5 p6` lines and one
`Behaviors pre post` line. Rotations are in radians.

| Shape | Code | Settings |
| --- | --- | --- |
| TCB | 0 | p1 tension, p2 continuity, p3 bias; p4/p5 are recomputed on load |
| Hermite | 1 | p4 in tangent (scaled by the neighbouring key spacing), p5 out tangent |
| Bezier 1D | 2 | LightWave turns it into Hermite on load, so it is not offered |
| Linear | 3 | none |
| Stepped | 4 | none |
| Bezier 2D | 5 | p1/p2 in handle time and value, p3/p4 out handle, offsets from the key |

- A key's shape governs the segment **arriving** at it.
- A hermite key's out tangent takes effect when the next key is TCB or
  hermite, and not when it is linear (evaluated positions at frame 15). Not
  tried with a stepped or Bezier 2D next key.
- Behaviours: 0 reset, 1 constant, 2 repeat, 3 oscillate, 4 offset repeat,
  5 linear, confirmed by evaluated positions.
- Reloading an item's unchanged motion left its parent, motion plug-in
  (`LW_Follower`), H limits, P controller and pivot alone. The only scene
  differences were in the 17th digit of two rotation values. Channel
  modifiers and expressions were not tested.
- `SetTCB t c b` changed every key at the current frame on the three position
  channels only (the choice seems to follow the current tool), and did nothing
  with no key at that frame. Not wrapped.
- `AddEnvelope` and `RemoveEnvelope` are still untried.

Tools: `lw_get_curves`, `lw_set_curve`.

## Crash after a write then a read

Testing the curve tools crashed Layout several times, with the same fault as
the other ring crashes: an access violation writing `0x18` at
`python27.dll+0xae5da` (in `PyObject_Call`), called through
`PyObject_CallMethod` from LightWave's Python bridge, `_pcore.pyd`.

The sequence that repeated it: two camera keys, a curve change on X, a curve
change on SX (refused, so its last command is `SaveMotion`), then `GoToFrame 0`,
a `get_scene_info` ring read with no pause, and `AddNull`. The null never
appeared.

| Variation | Rounds | Crashed |
| --- | --- | --- |
| The sequence as above (four separate runs) | first round of each | every time |
| Ring listener off, commands only | 5 | no |
| Listener on, commands only, no reads | 5 | no |
| Reads, but not the `get_scene_info` | 6 | no |
| 1 s pause before the `get_scene_info` | 8 | no |
| No pause in the script, the server's own wait | 8 | no |

My reading is that a ring read arriving while Layout is still busy with the
command before it makes the bridge run Python without its thread state. That is
a guess. What is measured is that waiting stopped this sequence from crashing.

So `_query` now waits until 1 s has passed since the server's last command.
Limits: shorter waits were not tried; it does not cover clicks in Layout or
commands from anything else; and it has not been tried against the other
crashes (for example the Undo after `lw_set_surface`). A read that follows a
command can take up to 1 s longer.


## Envelopes on settings (ROADMAP4.md category 3)

The SDK's command reference (`html/commands/layout.html` in
`lwsdk2019.1.zip`): `AddEnvelope <channel>` and `RemoveEnvelope <channel>`
"press the E button" for envelopes Layout itself maintains, on the selected
item, with the channel name the Scene Editor shows. All below checked live.

| Sent | Channels that appeared | Scene line |
| --- | --- | --- |
| `AddEnvelope Color` or `Color.R` (light) | `Color.R`, `Color.G`, `Color.B` | `LightColor (envelope)` |
| `AddEnvelope Intensity` (light) | `Intensity` | `LightIntensity (envelope)` |
| `AddEnvelope ZoomFactor` (camera) | `ZoomFactor`, `.LegacyZoomFactor` | `ZoomFactor (envelope)` |
| `AddEnvelope FocalDistance` (camera) | `FocalDistance` | `FocalDistance (envelope)` |
| `AddEnvelope Dissolve` (object) | `Dissolve` | `ObjectDissolve (envelope)` |

- A name the item does not have adds nothing and shows no dialog
  (`LightIntensity`, `FocalLength`, `LensFStop`, `ObjectDissolve`). Other
  settings may well have envelopes under names not tried.
- A new envelope has one key at frame 0 holding the present value.
- With a colour envelope, `LightColor` made no key, with or without a following
  `CreateKey` or with Auto Key on. `CreateKey` keys only the motion channels.
  So keys are written by the ring with `LWEnvelopeFuncs` `findKey`,
  `createKey`, `keySet` and `destroyKey`, as for node inputs.
- `keySet` with `LWKEY_SHAPE` takes an integer: 0 TCB, 3 linear, 4 stepped.
- Evaluated at frame 15 between keys at 0 and 30: a linear colour, intensity,
  zoom factor, focal distance and dissolve were each halfway. A stepped key
  held the previous value until its own frame.
- `RemoveEnvelope` asked for no confirmation at Alert Level Low or Medium, and
  the setting kept the value of the current frame.
- Surface node inputs are covered in "Surface node envelopes". An Undo after these key
  writes skips them, without a crash. Not tried: `lw_set_curve`
  settings such as tangents on these channels, which are not in motion files.

Tools: `lw_add_envelope`, `lw_remove_envelope`, `lw_set_envelope_key`,
`lw_delete_envelope_key`.


## Per-item settings (ROADMAP4.md category 2)

Formats from the SDK command reference, all checked live by reading back
through `LWInterfaceInfo` (`itemFlags`, `itemVis`, `itemColor`,
`itemColorRgba`, `itemIconScale`) and `LWItemInfo.flags` (`LWITEMF_ACTIVE`).

| Sent after `SelectItem` | Result | Scene line |
| --- | --- | --- |
| `ItemActive 0` / `1` | inactive / active | `ItemActive 0`, no line when active |
| `ItemLock 1` / `0` | locked / unlocked | `ItemLock 1`, no line when unlocked |
| `ItemVisibility n` | objects 0-7 (hidden, bounding box, vertices, wireframe, front face, shaded, textured, textured wire); lights and cameras 0/1 | first number of `ShowObject` / `ShowLight` / `ShowCamera` |
| `ItemColor 1`-`14` | that palette color | second number, **numbered differently** |
| `ItemIconScale s` | icon size | `IconScale` |
| `ItemShowChildren n`, `ItemShowChannels n` | Scene Editor arrows | `ItemExpand children channels` |

- `ItemColor 0` opens a "Select Color" window that blocks Layout. It is refused.
- The scene file numbers the palette its own way (command 1-6 are stored as
  8-13, 8-13 as 1-6, 7 and 14 unchanged). `itemColor` uses the command's
  numbering.
- An item on its default custom color reports a large, meaningless number from
  `itemColor`; the scene has `-1` and an RGB. No command puts it back.
- `ItemUnlock` with no argument did nothing; `ItemUnlock <id>` unlocked.
  `ItemLock 0` is used instead.
- The commands work on a locked or hidden item.
- `ItemShowChildren` also accepts an item ID before the number.
- `ObjectMeshGroup` has no entry in the command reference and was not tried.

Tools: `lw_get_item_state`, `lw_set_item_state`.


## Envelope channel names (ROADMAP4.md category 3)

Candidates came from the channel-name table inside `Layout.exe` and from setting
names, sent with `AddEnvelope` to a null, a mesh, a camera and all five light
types. A wrong name does nothing.

| Item | Names accepted | Live value matched a key |
| --- | --- | --- |
| Light (all five types) | `Color`, `Intensity`, `Range`, `ConeAngle`, `EdgeAngle`, `ShadowColor`, `ShadowMapAngle`, `Quality`, `VolumetricIntensity`, `FlareIntensity`, `FlareDissolve`, `FlareAngle`, `RingSize` | yes for colour, intensity, angles, shadow colour, quality, volumetric intensity (checked on a spotlight) |
| Camera | `ZoomFactor`, `FocalDistance`, `FStop`, `BlurLength`, `ShutterOpen`, `ShutterEfficiency`, `RollingShutter`, `OverSampling`, `Threshold`, `EyeSeparation`, `ConvergencePoint`, `ConvergenceToeIn` | yes, except `ShutterOpen` and `RollingShutter` (the camera read stayed 0) and `Threshold` (no read) |
| Object | `Dissolve`, `PolygonSize`, `ShadowOffset` | yes |
| Any item | `IK.FKBlending`, `IK.InitFrame`, `IK.SoftMin`, `IK.SoftMax`, `IK.GoalStrength`, `Ctrl.PosItemBlend`, `Ctrl.RotItemBlend`, `Ctrl.ScaleItemBlend` | no read |

- Every channel added to a spotlight, the camera and a null accepted a key and
  was removed again without a dialog.
- `Range` and the flare settings stored keys but were not confirmed by a read.
- Angles are radians.
- A light accepted `ConeAngle` whatever its type.
- Scene-wide envelopes also appeared in the scene file: `BackgroundColor`,
  `DynamicRangeMin`, `DynamicRangeLimit`, `FogMinDistance`, `FogMaxDistance`,
  `FogMinAmount`, `FogMaxAmount` and `RadiosityIntensity`. Which name made
  which was not pinned down at first, and most turned out to do nothing: see
  "Scene-wide settings".

**Crash during this survey.** Layout crashed with the same fault as in "Crash
after a write then a read". The ring had just handled `set_envelope_key` and
then `get_camera_properties` with no pause, and the `SaveSceneCopy` sent next
produced no file. The read wait covers commands, not the ring's own writes.
The trigger is not known and it was not reproduced.


## Motion path settings (ROADMAP4.md category 3)

Probed on nulls, with a saved scene copy diffed after each command.

| Command | Result |
| --- | --- |
| `PathAlignLookAhead t`, `PathAlignMaxLookSteps n`, `PathAlignReliableDist d` | Stored only while some channel is on align to path or align to velocity; silently ignored otherwise. Steps below 1 are raised to 1 and fractions cut; a negative distance becomes 0; a negative look-ahead is kept. |
| `SplineItem id` | Sets the item's spline; `SplineItem 0` removes it. A plain null is accepted. The item itself is ignored. |
| `XController 7` (Y, Z) | The spline controller (`LWMOTCTL_SPLINE`). Each channel takes only its own coordinate from the curve, so a path needs all three. |
| `SplineFit n` | 0 linear distance, 1 spline distance, 2 fit to spline. Stored only while a position channel is on the spline controller. 0 and 1 moved the item the same way on the test curve; with 2 it stayed at the curve's end, for reasons not understood. |
| `ClosedSpline 0/1`, `FlipSideSpline 0/1` | Sent with the curve object selected; `SplineFlags` bit 1 closed, bit 2 sideways. Without an argument they toggle. |

The test curve was an LWO2 file with one `CURV` polygon. The item's position
keys set how far along the curve it is.

Controller 6 is "Same As Item" (`LWMOTCTL_SAMEITEM`), earlier taken for an
invalid code. See "Same As Item". The `*ItemWorld` commands are options of
that controller, not world-space transforms.
\n

## Same As Item (ROADMAP4.md category 3)

Probed on nulls, with the transforms Layout reported and a saved scene copy.
`PositionItem`, `RotationItem` and `ScaleItem` are independent, and so are
their options.

| Command | Result |
| --- | --- |
| `XController 6` (all nine channels) | The channel takes that channel's value from the source. With no source it keeps its own. |
| `PositionItem id` | Sets the source; `0` removes it. The item itself is ignored. Lights and cameras work as sources. |
| `PositionItemBlend b` | own + b x (source - own). Values outside 0-1 overshoot. Saved as `CtrlPosItemBlend`, and animatable as `Ctrl.PosItemBlend` (`Ctrl.RotItemBlend`, `Ctrl.ScaleItemBlend`); while it has an envelope the command is ignored. |
| `PositionItemBlendMethod 0/1` | 0 interpolate. 1 compensate: own - b x source; for scale, own / source to the power b. |
| `PositionItemWorld 0/1` | Copies the source's world position (rotation, for `RotationItemWorld`) instead of its value under its parent. `ScaleItemWorld` does nothing, as the SDK says. |

`PositionItemFlags` in the scene is the method (1) plus world (128). Method and
world sent with no source are not saved, but apply once a source is set.

`lw_set_same_as_item` refuses a source that already copies the item, directly or
through others. What Layout does with such a loop was not tried.
\n


## Surface node envelopes (ROADMAP4.md category 3)

`AddEnvelope` acts on the selected item, so it can't reach a surface, and the
SDK hands a node input's envelope functions only to the node's own plug-in.
The envelopes are in the node graph the ring already saves and loads: not in
the input's `{ Attr }` value (see "Animated node inputs"), but in an
`{ Envelopes }` block beside it, one `{ EnvelopeData { Envelope ... } }` per
part (three for a colour), with the same `Key` and `Behaviors` lines as a
motion file. The same data is in saved object files (`ENVS`), which is where it
was first seen, after an `E` button was clicked by hand.

Confirmed live on a Principled BSDF, loading the edited text into an existing
surface:

- Adding, replacing and removing envelopes works, for a single value and a
  colour. Leaving the block out removes the envelope.
- Setting another input, and adding or removing a node, kept the envelopes.
- A colour keyed red at frame 0 and blue at frame 30 rendered red and blue. (The
  first render stopped at a Warning window about the render display; it rendered
  after OK.)
- `lw_set_node_key` and `lw_delete_node_key` work on envelopes made this way.
- A saved copy of the object kept the envelopes and reloaded with the same
  keys. Surfaces are stored in the object file, so a scene save alone does not
  keep them.
- It all worked with the Surface Editor open.

Tools: `lw_set_node_envelope`, `lw_remove_node_envelope`. The ring commands
`export_node_graph` / `import_node_graph` read and write only bare file names
in the exchange folder.
Not tried: node types other than Principled BSDF, three-part inputs that are not
colours, hermite or Bezier shapes, and the old non-node surface channels
(`LWSurfaceFuncs.setEnv`). As with the other node tools, two surfaces with the
same name are not told apart.

## Dynamics (ROADMAP4.md open item)

LightWave 2019.1.5 ships Bullet (`animate/Dynamics.p`) and the older FX
plug-ins (ClothFX, HardFX, SoftFX, ParticleFX; for those see "FX plug-ins").
Bullet registers its menu actions as generic plug-ins, so the Command Port can
run them:

- `Generic_DynamicsMake<Kind>` makes the selected items a body: Rigid, Static,
  Kinematic, Parts, Deforming, GeneralField, Vortex, Explosion,
  PointToPointConstraint, HingeConstraint, SliderConstraint,
  ConeTwistConstraint, SpringConstraint, 6DofConstraint. All 14 were made
  live, with no dialog. `Generic_DynamicsRemove`, `Generic_DynamicsReset` and
  `Generic_DynamicsEnable` (a toggle) work too.
- `Generic_DynamicsSetParam <item> <Key> <value...>` sets one setting. The item
  is its name, in quotes if it has spaces; an item ID does not work. `World` in
  place of a name sets the world's Gravity, StepsPerSecond, StartTime,
  TimeScale or Enabled. The keys are the ones in the saved scene. A choice takes
  its number: a word is read as 0 without complaint, so the tool checks.
- The scene stores everything: a `.DynamicsMaster` master block for the world
  and one `DynamicsMotion`, `DynamicsMeshDeformer`, `DynamicsForce` or
  `DynamicsConstraint` block per item, with `Type` 0-13 in the order above.

Confirmed live with a box over a floor, reading positions from
`lw_get_transform` at different frames:

- The box fell, hit the floor, tumbled and came to rest. Its fall matched
  0.5 g t^2 to within 0.02 m at gravity -9.8 and -2, and time_scale 0.5 slowed
  it as expected. A render at frames 0 and 30 showed the same.
- Settings changed by `SetParam` are not recalculated until
  `DynamicsReset`, so the tools send it. A moved keyframe was picked up
  without it.
- A new body is in density mode, so a mass has no effect until the mass
  specification is set to given mass; `lw_set_dynamics` does both.
- A force field of type force moved a 1 kg box ten times as far as a 10 kg one;
  type acceleration moved both alike and gave 1.503 m in 1 s for an expected 1.5.
- A sphere-shaped box landed without tumbling; a sleeping body stayed put.
- Items sharing a name are addressed as Layout numbers them, `box (2)`.

**Constraint bodies.** `ParentRigidBody` and `ChildRigidBody` (Attach Body 1
and 2) ignore `SetParam` with a name, ID or number. The user set them once on
the panel: each is stored as the joined item's ID (`1000000b`), 0 for none.
`lw_set_constraint_bodies` writes them by editing a scene copy and loading it.
Confirmed live on a hinge: detached, the box fell; attached again, it stayed
4 m up; the scene then matched the starting one apart from number rounding and
how object paths were written.

**Comparing what was written.** LightWave saves numbers in its own format, so
a block written with `2.5` reads back as `2.5000000`, which the tool reported
as a failure. Decimal numbers are now compared by value; whole numbers, words
and lines with quoted text still have to match exactly.

**Reloads in real projects.** A saved project names its files relative to
the Content Directory (`Objects/celica.lwo`), and loading a scene from a
temporary folder moves that setting, so those files would not be found. When a
scene uses files from inside the Content Directory, `_reload_edited_copy` now
writes the edited copy (`lwmcp_reload_*.lws`) into the Content Directory
itself, loads it and deletes it, so the setting never moves. Other scenes still
use a temporary folder. The copy is read and written so that names which are
not UTF-8 come through unchanged.

Confirmed live against a throwaway Content Directory with a space in its name,
for both `lw_set_plugin_settings` and `lw_set_constraint_bodies`: the object
named `Objects/crate.lwo` and a background image from inside it survived, the
Content Directory did not move, no dialog appeared and no file was left. An
image that nothing in the scene uses is dropped by the reload, as it is by
LightWave's own `LoadScene`. After a load LightWave writes full paths as
`C:folder/file`, with no slash.

Not tried: a large real project.

Not tried: collisions between several moving bodies, deforming and parts bodies
beyond creating them, envelopes on dynamics settings, baking the motion to
keyframes, constraints other than the hinge with bodies attached, `lw_undo`
after these commands, and the FX plug-ins. Angles are stored in radians and
passed through as they are.

## Snapshot: seeing the scene

`lw_snapshot` returns a rendered picture. Rendering inside Layout was not used:
it needs output, resolution and frame range changed and put back, and has
opened dialogs before. `lwsn.exe -3 -c<config> -d<content> <scene> <first>
<last> 1` renders in its own process instead.

The tool saves a scene copy and a copy of each object (`SaveObjectCopy`, since
surfaces live in the object file), rewrites the scene copy (`lw_mcp_snapshot`)
and renders with copies of the configuration files. The rewrite saves only
`Final_Render`, sends every buffer, legacy output and cache path to the
temporary folder, and drops the connector's own master plug-ins.

Confirmed live on the test scene:

- A 480x270 frame took about 2.5 s; no dialog, and the scene copy, selection
  and user configuration folder were the same before and after.
- An unsaved colour change showed, both through the Principled BSDF's Color
  input and through `lw_set_surface`. Physics is simulated by the renderer.
- A second camera chosen by name rendered from its position.
- Relative object paths under a Content Directory with a space in its name
  rendered (run directly, since the tool repoints objects to their copies).

Not checked: a heavy scene, textures from a real project, scenes with image
filters that write files of their own, a remote LightWave (refused), and
whether `SaveObjectCopy` affects Layout's unsaved-object prompt. Bone selection
is not restored after the object copies.

## Object size and position

`lw_get_bounds` answers how big an object is and where it sits. LightWave has
no query for it in the listener, but `SaveTransformed` writes an object with
its points in world coordinates, so the tool exports each object to a temporary
folder and measures the file (`lw_mcp_lwo`). Only items the scene loads with
`LoadObjectLayer` are selected: an object export with a light selected opens a
dialog.

Confirmed live, each against a value worked out independently:

- A tilted box at y = 4 measured its rotated extents around that centre.
- Under a parent turned 90 degrees and scaled 2x, and with its own position and
  scale, the box was exactly where the arithmetic put it.
- Moving the pivot to the base shifted it by the expected amount.
- Each layer of a two-layer object exports by itself, with its own movement.
- A swinging rigid body's measured centre matched its simulated position.

Nine items took 9 s on the test scene, which was unchanged afterwards. A curve
object exports with no points, so it is reported as unmeasured.

Not checked: bone, morph and displacement deformation, subdivision surfaces,
and how long a large scene takes.

## Making objects

`lw_create_object` writes an LWO2 file (`lw_mcp_lwo`) and loads it: box, plane,
sphere, cylinder, cone, or a mesh given as points and polygons. It never
replaces a file, and the path is the caller's to choose because the scene keeps
using it. A polygon shows from the side where its points run clockwise.

Confirmed live: all six loaded with no dialog, measured the sizes asked for,
and rendered with their colours, the curved ones smooth and every face visible.
No Modeler is involved. Not tried: meshes over 65,279 points (the long index
form), UV maps, and more than one surface or layer per object.

## Baking dynamics

LightWave's own `bake_motion.ls` opens a requester, so `lw_bake_dynamics` does
the baking: it plays through the frames, reads each rigid body's position and
rotation from the listener, and writes linear keys into the item's saved motion,
loaded back with `LoadMotion` and checked. All bodies are read before anything
is written, and all keys are written before any body leaves the simulation.
Rotations are kept continuous, since a heading that wraps would spin the object
between two keys.

Confirmed live with a tumbling box, a box parented to a turned null (keyed in
its parent's coordinates) and a box held by a hinge; 41 frames took about 70 s:

- Each key matched the simulated position, and free fall matched the arithmetic.
- A saved motion holds no plug-in lines, so loading one leaves the dynamics on.
- Jumping to a frame simulates the same as stepping there, so `step` is safe.
- A body left kinematic plays one physics step behind its keys (2.5 cm at
  4.6 m/s). With dynamics removed it plays them exactly.
- Keys between frames 0 and 1 give a rigid body a starting speed. A baked body
  set back to rigid therefore lands a few centimetres away from the first run.
- After a motion is loaded, Layout shows the cached simulation until
  `DynamicsReset`.

Not tried: several hundred frames, bodies with a moved pivot, and bodies that
hit each other.

## FX plug-ins

`lw_apply_plugin` adds them without a dialog: `FX_MotionDrive` (ClothFX),
`FX_Distortion` (SoftFX) and `FX_Break` (HardFX) as displacements;
`FX_Collision`, `FX_Gravity`, `FX_Wind` and `FX_Emitter` as custom objects.
`Generic_FX_Start`, the panels' Start button, calculates over the scene's frame
range and needs no dialog.

The saved blocks have no field names. `lw_mcp_fx.py` maps cloth, collision and
gravity: each setting was changed in the panel and the saved scene compared, or
written into the scene and read off the panel. The panel's tabs and menus take
only real mouse clicks, and text set in its fields in the background shows but
is not applied.

Confirmed live:

- A cloth drapes over a ball once `collision_detect` is set (it starts as
  none); with `type` object it rests on the surface, with sphere on `radius`.
- A `bounce_percent` of 0 lets the cloth fall straight through.
- `fix` by point set holds those points; by surface name, the whole surface.
- Gravity from an `FX_Gravity` null or from the cloth's own setting moves a
  cloth the same way.
- The collision types and modes are saved as their menu position.

Waiting for a calculation:

- It opens a "Dynamics Calculating" window that closes when done. A ring ping
  sent about a second in was followed by Layout crashing at frame 51 of 121.
  The same settings calculated to the end with nothing sent, so
  `lw_calculate_fx` only watches the windows until that one has gone.
- After the crash the ring still answered "pong" behind the crash reporter, so
  the tool looks for that window too.

Limits:

- `lwsn` does not have Layout's calculation, so `lw_snapshot` takes the shapes
  from Layout ("FX shapes in snapshots").
- Once, after adding soft and hard body sheets, both cloths stayed flat through
  a calculation. Changing one cloth's settings and recalculating cured it; the
  same values did not do it again.
- Particles: "Particles in snapshots". The other plug-ins' settings: "Settings of
  the other FX plug-ins".

## Setting a target did not aim the item

Found building a scene with only the MCP tools: `lw_set_target` reported
success and the camera kept looking straight ahead.

- `TargetItem` records the target (`lw_get_hierarchy` shows it) but leaves the
  H and P controllers on keyframes, so nothing turns. Reproduced on a new null,
  camera and light. The earlier live checks had only looked at the hierarchy.
- With H and P on targeting all three turned to the target and followed it.
- Layout's own Target Item field evidently sets them: all 23 targeted items in
  the scenes on this machine have `HController 1` and `PController 1`, and none
  has `BController`.

So `lw_set_target` now switches H and P from keyframes to targeting and reads
them back. Other controllers are left alone and reported. The ring reads motion
options by name only, so a bone (given by ID) gets its target and nothing else.

Confirmed live: null, keyed camera and point light aimed at [3, 3, 3] read
heading 45, pitch -35.26; a new target was followed; a keyed bank of 30 stayed;
a P channel on align to path was left there.

## Reply format

Every reply reached Claude as JSON escaped inside JSON:
`{"result":"{\"result\": {\"scene_name\": ...}}"}`. The tools are declared
`-> str`, so the MCP library gave 196 of the 197 an output schema and sent each
reply twice: the text, and the same text wrapped as `{"result": "..."}`, which
is the copy the client showed. `_PlainReplyServer` turns structured output off
for every tool, so a reply is the tool's own JSON, once. The tool list also
shrank from 254,705 to 225,323 bytes without the schemas. A new tool needs
nothing extra: `@mcp.tool()` gets the same default.

Checked here with mcp 2.3.0 over stdio; mcp 1.x is covered by CI only.

## Rotations read back in degrees

Rotations were set in degrees and read back in the SDK's radians. The read
tools now convert, and say so with `rotation_unit` (or `unit` on a channel):
`lw_get_transform`, `lw_get_motion_options` (offset, limits, pivot),
`lw_get_channels` (Rotation.H/P/B), `lw_get_bones` and `lw_add_bone` (rest
rotation), and the diaphragm rotation in `lw_get_camera_properties`. The field of
view in both camera reads followed (`fov_unit`); 45.24 degrees for a 24 mm lens
on 20 mm film is what the lens formula gives.

- The conversion is in `server.py`; the ring still sends radians, so it needs
  no reload, and baking and the write tools' checks use its numbers as before.
- Values are rounded to four decimals: the SDK's are single precision, so 45
  arrives as 45.0000013.
- Still radians: angles that are also set in radians (dynamics settings,
  envelope keys such as ConeAngle).
  (`cone_angles` followed later, see "Backdrop warning and cone angles".)

Confirmed live on temporary items: a rotation of 10, -20, -780, its keys, a
-90 to 45 limit, a pivot and a bone's rest rotation of 10, 20, 30, and a
diaphragm rotation of 20 all read back as set. The controller offset is
converted too, but has only ever read 0.

## Backdrop warning and cone angles

- Setting the flat backdrop colour while Gradient Backdrop is on changes
  nothing visible, and the other way round. `lw_set_backdrop` now reads the
  checkbox and returns a `warning`; it does not change the checkbox.
- The checkbox can be read after all: `LWBackdropInfo.type` is 1 with it on and
  0 with it off. Toggled twice live, it matched `SolidBackdrop` in a saved scene
  copy each time.
- `cone_angles` ([cone, edge]) in `lw_get_light_properties` and in
  `lw_set_light_properties`' read-back is in degrees, the unit both angles are
  set in. A cone of 40 and an edge of 10 read back as 40 and 10.

## Animated preview

`lw_preview_animation` renders a range of frames the way `lw_snapshot` renders
one (same scene copy, same renderer) and writes them into one `.html` page with
a pause button and a frame slider. It returns up to five of the frames.

- `lwsn` takes first, last and step, so the scene is loaded once. The demo
  scene's 61 frames at 480x360 took about 32 seconds in all; the page was
  8.5 MB. The limit is 300 frames, since the page holds them all.
- A frame from a range is byte for byte the snapshot of that frame. Checked on
  baked blocks and on a rigid box that was not baked.
- A web page needs no image library or ffmpeg, neither of which is installed.
- The page plays by the clock. The first version showed one picture per
  repaint, which became slow motion in a browser that repainted slowly; it now
  skips pictures instead. Seen in a hidden browser pane only, so how smooth it
  is on a normal screen was not measured.

## FX shapes in snapshots

The command line renderer can't calculate cloth, soft or hard FX, so
`lw_snapshot` and `lw_preview_animation` take the finished shapes from Layout.

- For each such object, Layout goes to every frame needed and exports it with
  `SaveTransformed` (world positions, every deformation included): 61 frames of
  a 625 point cloth took 2.7 seconds. The playhead and selection go back.
- The shapes become one MDD point cache. In the scene copy the FX block is
  replaced by LightWave's own reader, `MD_Plug`, with its default flags. Those
  put points at the file's world positions whatever the item's motion: an item
  moved, turned and scaled differed from the reference picture in 46 of 230,400
  colour values. Flipping four of the seven flags broke it.
- The item's other deformers are switched off, since the shape has them already.
- A subdivided object exports as finished polygons (5329 points for 625), so the
  renderer loads that exported mesh for that one item.
- What can't be drawn this way is listed in `not_shown`.
- A scene file has an object's bones before its mesh plug-ins, so the plug-ins
  of a boned object were taken for its last bone's (FX and plug-in settings
  too). In 400 scenes on this machine, every plug-in after a bone was a mesh
  one; they now go to the object.

Confirmed live: a cloth over a ball, a subdivided cloth under a moved, turned
and scaled parent, a soft body on a character with bones, and a hard body. Particles:
"Particles in snapshots". FX_Link and FX_MetaLink: "Hard bodies and FX_Link in
snapshots".

`bounce_percent` of a collision object is also how firmly it holds things out.
A cloth with a 0.02 m offset on a ball whose top is at 0.90 m came to rest at:

| bounce | top of the cloth |
| --- | --- |
| 10% | fell through ball and floor |
| 50% | 0.889, the ball pokes out |
| 75% | 0.912 |
| 100% | 0.917 |
| 200% (the plug-in's start) | 0.920 |

So `lw_set_fx_settings` warns below 100.

## Unsaved surface changes

Surfaces live in the object files. The scene reload behind
`lw_set_plugin_settings`, `lw_set_fx_settings` and `lw_set_constraint_bodies`
reads those files again, so a surface change not yet saved was gone without a
word. Found when an animated colour vanished from the test scene.

Now, around the reload:

- Every object is copied before and after with `SaveObjectCopy`. An unchanged
  object gives the same bytes each time, so any difference is a loss. (Compared
  with the file on disk it always differs: Layout rewrites it.)
- The surfaces' node graphs are exported before, in binary, which keeps the
  envelopes, and loaded back into the objects that differ. Then those are
  copied and compared once more. (Changed since, see "Trial on a heavy scene": pictures
  need more than that.)
- What still differs is reported as CHANGES LOST, with the folder holding the
  copies made before. That includes a surface name used by two objects, since
  the ring finds surfaces by name only.
- If the objects can't be copied first, nothing is loaded.

Confirmed live: two unsaved envelopes on two objects came back byte for byte,
and one on two objects sharing a surface name was reported, its copy holding the
animation. With six objects a change with nothing unsaved took about 12 seconds,
7 before.

The half second pause between selecting an object and copying it turned out to
be unneeded (same bytes, 0.2 instead of 3.2 seconds for six objects), so
snapshots are quicker too.

**`lw_set_surface` crashes Layout.** Twice in two tries, on a sphere from
`lw_create_object`, in a session that had also loaded a node graph: once found
when the next command got no answer, once within a second with nothing sent after
it. So the crashes noted above as "an Undo after `lw_set_surface`" may have been
this one. Not fixed.

**After a restart, without the Master Plugins panel.** With the Command Port on
(type `Generic_Py_lw_enable_command_port` in the Command History window),
`RemoveMaster LW_MCP_Ring4` then `ActivateMaster LW_MCP_Ring4` brings the ring
up. The copy Layout loads by itself at the start does not answer.

## lw_set_surface without the crash

`lw_set_surface` wrote through `LWSurfaceFuncs.setFlt` in the ring. Every use on
Dec 30 2026, four of four, crashed Layout within about a second, with nothing
sent after it:

- colour, glossiness and specularity on one surface, smoothing on another
- colour and glossiness together
- smoothing alone, on a surface whose node inputs had been edited
- smoothing alone, first thing in a clean session, on a new sphere

So the property, the surface and earlier node edits don't matter. It did work
when it was written (see "Surface/material writes"); what differs is not known.

**Where it dies.** The dumps Windows kept of all four crashes, and those
of two crashes on Dec 22 and 29, show the same fault: a write to address 0x18 at
`python27.dll+0xae5da`, called from `_pcore.pyd` and `pcore_adapter.dll`, called
from Layout. That looks like Layout calling into its Python layer with no Python
thread state set, which a plug-in can't repair. It is my reading of the stack, not
confirmed.

**The replacement.** The flat properties are inputs of the shader node, so the
server exports the node graph once, edits the wanted value lines, imports it once
and exports again to check. Confirmed live: the call that had crashed, all seven
properties at once on a Standard shader, four on a Principled BSDF, and 12 more
in a row with object saves in between. An animated Diffuse kept its keys when the
colour was set. `lw_get_surface_info` reads the new values, except a Principled
shader's Luminous, which it shows as 0.

**Smoothing** is not in the node graph; see the next section.

The ring's `set_surface` command is removed. A ring loaded earlier still has it,
but nothing sends it. The older notes above that blame "an Undo after
`lw_set_surface`" probably saw this crash.

## Smoothing

Jan 1 2027. `LWSurfaceFuncs.setFlt(surf, SURF_SMAN, radians)` works from the generic plug-in `LW_MCP_Graph`. From
the ring the same call crashed Layout every time. Live: about 50 changes in textured view, some between picture
changes, saves and undos, no crash.

- **The value** is an angle in radians, `SMAN` in the object. Rendered on a sphere whose faces meet at about 30
  degrees: smooth at 89.5, facets at 20, 0 and -89.5. Modeler's boxes have -89.5, so a negative angle is taken to be the
  Smoothing box switched off. The tools use degrees.
- The ring doesn't know `set_smoothing`, only the plug-in does, so nothing can send it the crashing way.
- **Across a scene reload** an unsaved angle is put back, like the node graphs ("Unsaved surface changes").
- **A false "CHANGES LOST" is fixed.** Reading a surface with `getFlt` makes LightWave write `COLR`, `LUMI`, `DIFF`, `SPEC`,
  `GLOS`, `REFL` and `TRAN` into the object from then on, with what the shader held at that moment. After another
  change they are out of date, and the check after a reload took that for a loss. It now leaves them out when the
  graph itself was compared.

## Recent Scenes

Layout adds every scene it loads to Recent Scenes (`RecentSceneFile` lines in its
config, 32 at most, newest last). The settings tools' reload loaded a randomly
named copy each time, so 32 changes pushed out all of the user's own entries.

Layout keeps one entry per file and moves it to the end when the file is loaded
again (checked with two files loaded in turn). So the copies now use fixed names,
`lwmcp_reload_1.lws` and `_2.lws`: two entries at most, or two more for each
Content Directory a copy has to be written into. Confirmed live: four FX changes
added two entries. Two names are needed because a load is recognised by the
scene's filename changing.

After a reload the open scene is that copy, so Save in Layout writes to its name.
An existing file is therefore never overwritten: the next free name is used, up
to `_4`, then a random one. The temporary folder is removed when it is empty.

`SaveSceneCopy` adds no entry. No command was found that loads a scene without
one or that removes entries.

## Reading bones

`lw_get_transform`, `lw_get_channels` and `lw_get_motion_options` answered "item
not found" for a bone, because the ring's `_find_item` only looks at objects,
lights and cameras. It stays that way on purpose: the light, camera and object
readers use it, and what they would do with a bone's id is not known. The reads
that make sense on a bone use `_find_item_or_bone`, which tries `_find_item`
first and then every object's bones, by name or id.

- Bones of different objects can share a name (a clone keeps them all). Such a
  name is refused with the ids.
- The server takes a bone's name for keys, curves, envelopes and motion options.
  Other tools refuse it and give the id, so that a command meant for an object
  isn't sent with a bone selected. An id is taken everywhere, as before.
- `lw_get_transform` also reports `world_position`, for any item.

Confirmed live on a chain of four bones with keys: the keys, rest pose and
curves match the saved scene; at a bent frame (three joints at 22 degrees) all
four world positions matched a separate calculation to 0.000001 m. Setting a key,
a curve shape, a limit and an IK envelope by name, and deleting a key, read back.

## Settings of the other FX plug-ins

`lw_get_fx_settings` and `lw_set_fx_settings` now name the settings of wind (11),
particles (43), soft bodies (47) and hard bodies (39). The positions were found by
loading a scene with a different known number in every position and reading the
panels, and the menus by opening them.

Checked on Layout 2019.1.5:

- Every setting, with a distinct value, came back unchanged from a saved scene:
  all of a plug-in's together, twice, and each one alone (alone, an emitter's
  `start_frame` was not kept; see below). Map and surface names
  were not kept in that test, as its items were nulls. On an object `jelly`,
  SoftFX kept that surface's name in `operator1_map`; the other name fields were
  seen in the panel with `<all>`.
- A hard body with `gravity` -9.8 fell 0.76 m in 0.4 s (0.78 by the formula) and
  came to rest on a `plane` or `object` floor. Its size and place were right.
- A soft ball whose key stops at 1.8 m swung on to 2.44 m and back.
- Wind of 3 m/s moved a hard body (`wind_effect` accelerate) 0.74 m in 24 frames
  at resistance 1, 0.01 m at the default 0.01, and not at all at power 0.
- Wind of 3 m/s in x carried 31 particles 0.41 m sideways on average within 30
  frames, the oldest 1.1 m (`lw_get_particles`, emitter resistance 1).

Things to know:

- Whole-number positions must not get decimals. LightWave takes the rest of the
  number for the next value: a `.25` was looked up as a file, and Layout crashed
  after that window was cancelled. The tool refuses them.
- Some values are saved twice (the birth rate) or bring lines of their own
  (`rotation` random), so the tool compares the named settings after a reload,
  not the lines. A map the object doesn't have is dropped by LightWave; the
  answer names the setting that was not kept.
- An emitter's `start_frame` is only kept with `fixed_start`, so setting it turns
  that on.
- A collision of type `infinite` is everywhere, so a hard body is always inside
  it: the brick jumped to the origin and spun. Use `plane` or `object` for a floor.
- A SoftFX or HardFX with an envelope or texture has extra lines and is refused.
- Not named: motion files, the emitter's Target, HardFX's and SoftFX's Group,
  exclusive collisions, feedback and playback options, and a few numbers whose
  meaning was not found.
- That crash came in the middle of a reload, and left the Content Directory on
  the reload's temporary folder: "Content Directory after a crash".

## Content Directory after a crash

A reload points the Content Directory at a temporary folder for some seconds.
Layout crashed in one, and started with that folder afterwards: its config was
last written at the time of the crash and named it. The next settings change
would have taken the temporary folder for the real one and kept it.

- Before the move the real folder is written to `_mcp_content_directory.json` in
  the exchange folder. It is marked `away` until the folder was read back.
- While `away`, the next read of any kind puts the folder back first. It does
  nothing while Layout doesn't answer, if the folder is already another one, or
  if the real folder no longer exists.
- Later the record still counts for `lw_get_content_directories` and for a
  reload. Many reloads after the crash the config still named the temporary
  folder, so a Layout that is killed would start on it again.
- Another server's record is left alone for a minute, as it may be reloading.
- A failed load whose folder could not be checked says so, with the real folder.

Confirmed live by pointing Layout at the temporary folder with a record, as a
crash leaves it: a ping, `lw_get_content_directories` and an FX change each ended
on the real folder, and none of the 31 folder settings had changed. A real crash
in the middle of a reload was not repeated.

AutoConfirm is on during a load too, but is not in Layout's config.

## Mirroring, replacing and layer names

The rest of ROADMAP4.md category 2, tested on small objects made for it.

| Command | What it did |
|---|---|
| `Mirror` | "Unknown command", in an error window, although its name is in Layout.exe. |
| `ReplaceWithObject file` | Swapped the geometry; ID, keys and children stayed. With a two-layer file it took layer 1. |
| `ReplaceObjectLayer n file` | The same for one layer. A layer the file lacks (2, in a file with 1 and 5) DELETED the item without a word; layer 7 of a one-layer file loaded its only layer. |
| `ReplaceWithNull name` | Turned the object into a null of that name; the rest stayed. |
| `RenameLayer n name` | Renamed the layer for every item that uses it. "big hat" became "big", quotes included. On a one-layer object: an error window. |
| `RenameLayerID id n name` | Opened the "Rename Item Layer ID" window, arguments or not. Not wrapped. |
| `EnableFromSelection`, `DisableFromSelection` | No difference in a saved scene or in the selection, with one object selected. Not wrapped; `lw_set_item_state` sets `active`. |

Error windows appeared with Alert Level 0 too, so the tools check for these cases
before sending anything.

`lw_mirror_item` clones and then loads a reflected motion file, so it covers every
key and curve setting. LightWave's own `mirroritem.ls` negates X, H and B on a
clone, which is the same thing for X without the shape. The reflection used here
also turns the item's own X around; that makes each axis a change of a few
channels: x is -X, -H, -B; y is -Y, -P, 180 - B; z is -Z, 180 - H, -B. A negative
X scale then reverses the shape. Below a flipped item the children need no change.
Without the flip each child is reflected in X inside its parent.

Checked against points written with `SaveTransformed`, for a lopsided parent and
child with different keys and a moved, turned pivot, at a key and between two
keys: the copies were within 0.000001 m of the exact mirror image for x, y and z.
So was a turned pivot on the mirrored item itself, under a parent. Without the
flip a symmetric box matched too, unless its pivot was off centre in X: the copy
is then off by twice that, since the shape itself is not reversed. A light and a
camera read back at the mirrored position and rotation.

Replacing the only item that uses an object file drops surface changes that were
not saved to it, and nothing asks: a red wedge was grey after a null and back. With
a second item on the same file the red stayed.

Not tested: bones, mirrored motion plug-ins and expressions, and IK.

## Light nodes and projected pictures

A light has a node graph like a surface. `LWLightInfo.nodeEditor(light)` gives it,
so the ring's node tools take `light:<name or id>` where they take a surface
(a surface that really has such a name wins). Confirmed live on a light: list, inputs,
add, connect, disconnect, remove, move, read and set values, add and remove an
envelope, and add and delete its keys.

- The root node is "Light Shader". As with "Surface", `byIndex` leaves its last
  input (Volumetric Color) out, so the ring adds it by name.
- Envelopes are found by searching the groups under the light's `chanGroup`. The
  old `nextGroup` crash came from passing an item ID; this passes the group.
- `LightSaveNodes <id> "<path>"` and `LightLoadNodes` do the same from the Command
  Port. Without quotes round the path nothing is written. A wire to an input that
  doesn't exist is dropped without a word.

**Projection images are gone.** The SDK's scene format page says nodal light shaders
replaced them, and `ProjectionImage` is not in Layout.exe. The replacement is an
Image node (planar, Z axis) wired into Illumination Color, with its picture stored as
`{ Image { Clip { Still "path" } } }`. That is what `lw_set_light_projection` makes.

What the light's nodes see was measured in renders, with bands of color:

| Light | One unit in X and Y | Y |
|---|---|---|
| spot | the cone is 2 wide at every distance, so a picture grows like a projector's | down |
| distant, point, area, linear | a metre, the same at every distance | up |

So the scale is 2 and Y is negative for a spot light. All five kinds were then seen
upright and unmirrored, and a red light showed only the picture's red. The Image
node's reference object is left empty: it goes stale when the light is renamed, and a
spot light's render was the same without it.

**A wrong node type hangs Layout.** `Multiply` (shown in the Node Editor, but stored
as `Vec Mul`) opened "Plug-in Missing"; clicking No did nothing, one core stayed busy
and Layout had to be ended. `lw_add_node` now refuses types that aren't in a list
read from object files LightWave saved, or in the graph already.

**One tile of a loaded tile set** can't be projected: LightWave swaps in the whole set (`{ UDIM` instead of
`{ Still`). The tool then loads the light's old nodes back and says so (Jan 1 2027). A copy of the
file with another name works, and so does the tile once the set is removed. Seen on the way: a new picture
is listed twice in the Image Editor after this tool, which does no harm but is not looked into.

Values of simple nodes came next: "Values of simple nodes". Not tested: a picture in the volumetric beam,
image sequences.

## Values of simple nodes

Materials (Principled BSDF, Conductor, Dielectric, SSS, Multiply Material) and the
Add node keep their values in `{ Attributes }`, which the ring plug-in parses. The
others write them straight into the node's `{ Data }` block. `lw_mcp_nodevalues.py`
handles that form on the server, so the ring did not change. The server asks the ring
first and uses this only when the ring found no values.

| In the text | Type | Example |
|---|---|---|
| `{ Name { VariantParameter 3 0 { ParameterValue <numbers> <count> } } }` | `vparam`, `vparam3` | FgColor, Scale, Opacity |
| `Name <number>` or `{ Name <number> }` | `number` | Blending, Axis, UTiling, MipMapStrength |
| `Name "<text>"` | `text` | UV, ReferenceObject |
| `{ Image { Clip { Still "<path>" } } }` | `image` | Image, NormalMap |
| `{ Keys ... }` | `keys` | Gradient |

- **Animation:** `<count>` is 0, or 1 or 3 followed by that many `{ Envelope }` blocks,
  in the same form as the materials' ones. Taken from a scene file, then loaded and
  read back. Rendered: an animated FgColor and BgColor on a Crumple node were dark at
  frame 0 and bright at frame 30.
- **Key tools:** `lw_set_node_key`, `lw_delete_node_key` and `lw_get_node_channel` go
  through the channels: `Scalar`, `Color.R`, `Position.X`, `Rotation.H`. An animated
  FgColor or BgColor did not show up there. `lw_set_node_envelope` and
  `lw_get_node_values` work for those.
- **Gradient keys** are a flat list of ShowInput, Name, Position, Color, Alpha, Lock and
  Mode for each key. The names come from a table in `shadingsys.dll`. Mode is the way
  to that key from the one before. Measured in renders: 0 spline (it bulges past two equal keys), 1 linear
  (flat between them), 2 stepped. Keys open for wiring (ShowInput 1) are not
  replaced, since their wires would be lost.
- **Rotation is in radians:** a bank of pi/2 turned a left-to-right ramp into a
  top-to-bottom one.
- LightWave cuts a fraction off a whole-number setting (Blending 1.5 became 1). The
  tool reports that as an error with the value held.

Confirmed live on a light and on a surface: Color, Scalar, Crumple, Gradient, Image and
NormalMap (its picture only through the text). Bump Layer, Scalar Layer and Color Layer
hold old-style texture layers: "Texture layers".

## Rendering selected objects

`RenderSelected` takes no argument and renders the current frame with only the selected
objects; selected lights and cameras make no difference. Tried with a red and a green
box: each alone, then both.

- It writes no file, even with an output path, a PNG format and Save on ("Output
  Files: none"). Only the screen shows the result.
- **It always ends in a wait.** The Render Status window stays open until someone clicks
  Continue, with Auto Frame Advance on as well. `RenderFrame` does the same.
- With no render display set it first asks "No render display active. Turn on Image
  Viewer?" (window "Render Selected Objects").
- `SetRenderDisplay` with no argument opens a window. With a name that doesn't exist it
  switches the display off, and `SetRenderDisplay IView` did not bring it back; answering
  Yes to the question did. A saved config said `RenderDisplay IView` all along, so it is
  no proof of the present setting.

**Commands sent during that wait are dangerous.** Reads work, but commands are kept until
the window closes, and the selecting one was lost: a move meant for a box
moved the camera. So `_SettlingLayout` now refuses to send anything while a window named
"Render Status..." or "Render Selected Objects" is open (only `AbortRender` and ring
reads pass). It looks at this machine's windows, so it can't help with a remote Layout.
`AbortRender` did not close the window of a finished render. Sent while the question
was open, it stopped the render that followed.

`lw_snapshot(only=[...])` and `lw_preview_animation(only=[...])` get the same picture with
no window: in the scene copy every other object, nulls included, gets `ItemActive 0`.
Confirmed in renders: the named boxes only, and a box parented to a left-out one kept its
place to the pixel.

## Render settings files, presets and buffer sets

| Command | What works |
| --- | --- |
| `SaveRenderSettings "<path>" <flags> "<name>" "<comment>"` | path **in quotes**; flags 1 = Render tab, 2 = Global Illumination tab, 3 = both, anything else tried (0, 7, 255) writes nothing. The name in the file is the file's own, the comment stays empty. Replaces a file without asking |
| `LoadRenderSettings <path>` | plain path, spaces are fine. A missing or wrong kind of file is ignored silently |
| `SaveRenderPreset <flags> "<name>" "<comment>"` | same flags; goes to `presets/Render Properties/Render Settings Preset/WorkSpace/<number>` in the user's config folder. Without quotes the preset has no name |
| `SaveBufferSet <path>` | plain path only; in quotes nothing is written. No argument opens a window |
| `LoadBufferSet <path>` | restores render/save switches, folder, name and format of every buffer; adds custom buffers that are in the file, keeps ones that are not |
| `SaveBufferSetPreset` | always opens "Buffer Preset Name", with a name given as well. Not wrapped |
| `SyncBufferSet` | logged; what it does was not found out |

**`SaveRenderSettings` was wrongly listed as doing nothing.** On the first tries
the right form wrote no file either. Later the same form worked every time, with the
Render Properties panel open or closed. In between the panel had been opened for the first
time, so that is the likely cause, but it was **not confirmed** with a restarted Layout.
The tools open the panel, repeat and close it again if no file appears.

Checked by changing settings, loading and comparing the whole saved scene. Diffuse
Bounces belongs to the Render part, GI on/off to the GI part. Not in either: Ray Cutoff (kept its value through save and
load), last frame, backdrop.

The files are `FORM PST_` with `NAME`, `DESC`, `CMNT`, `THUM` (a blank thumbnail), `POWN`,
`PSUB` (kind), `PDAT` (values) and `PARM` (tab names). The same settings give the same
`PDAT` each time, so `lw_load_render_settings` saves before and after a load and compares.

## Loading items from another scene

`LoadElementsFromScene <number> <path>`: 1 objects, 2 lights, 4 cameras, added together;
the path without quotes, spaces are fine. Found in LightWave's own scripts
(`add_moveme_camera.py`). It had been written off after one try with an item name.

What it does, compared line by line with the source scene:

- Items arrive with motion, bones, parents and settings; links point at the new copies,
  also when the same scene is loaded twice. Frame range, frame rate, render settings,
  backdrop, Content Directory and the Recent Scenes list don't change.
- **A camera loaded without objects keeps its target's old number**, which can be any
  object of the open scene. A light in the same position loses its parent instead.
- Files are looked for in the Content Directory and in the scene's own project: the folder
  above the scene's, or above a "Scenes" folder it is somewhere inside. Two pictures with
  the same name in different projects were kept apart. From a copy of the scene somewhere
  else pictures are not found, even when they were loaded before.
- A file that is not found stops Layout at "File Not Found"; No leaves an empty stand-in.
  `AutoConfirm` does not answer it.
- A scene in format 3 or 5 (LightWave 6 to 2015) stops it at "Load Older Scene Version".
  No loads it. **`AutoConfirm` answers Yes**, which asks for a folder to copy everything to.

So `lw_load_from_scene` works like this. Everything, or items that use files: the scene
file itself is loaded, then the new items that were not asked for are deleted. Lights,
cameras and nulls only: a trimmed copy in a temporary folder, with links to the rest taken
out. An item brings its children and parents, because deleting an object deletes its
children too, and without its parents it would move. Missing files and old formats are
refused unless `attended`.

Scenes in format 3 have no item numbers; links count the objects, lights or cameras from
0, so a trimmed copy has them counted again. Of 1,685 scenes read on this machine 1,256
were format 3, 118 format 5 and 311 format 8.

Not covered: picture sequences and files named in light or plug-in settings are not
checked beforehand, so Layout may still ask for those (the tool then says so). Links inside
plug-in settings to items that stay behind are not reported.

Found on the way: `ClearAllObjects` in a scene without objects stops at an error window;
`lw_clear_items` no longer sends it then.

## Sound on the timeline

| Command | Seen live |
| --- | --- |
| `LoadAudio <path>` | plain path, spaces are fine; replaces the sound that is there. In quotes: "Can't open preview file" |
| `ClearAudio` | removes it; harmless when there is none, and while it plays |
| `PlayAudio` | no window, Layout keeps answering, the current frame stays. Not confirmed by ear, so not wrapped (`lw_run_command` can send it) |
| `ToggleAudioScrubbing` | shows in neither the scene nor the settings file, so not wrapped |

The scene file holds it as `LoadAudio <path>` and `AudioStartTime <seconds>`, which is how
it is read back. No command for the start time was found, and loading a scene with another
one was not tried.

Loaded: WAV with 8, 16 and 24 bits, 32 bit floating point, mono and stereo. The
"extensible" type (format 0xFFFE, common for 24 bit files) stops Layout at "The specified
WAVE format is not supported in Direct Sound", so files are checked first.

`beats` are frames at least a quarter of the loudest frame louder than the one before. A
file with clicks at 0.5, 1.0 and 2.2 seconds gave frames 15, 30 and 66 at 30 frames per
second. Music with a steady level will show few of them; use `levels` then.

### Sound in the animated preview

`lw_preview_animation` puts the stretch of the scene's sound that belongs to its frames into
the page: mono, 16 bit, 22 to 44 kHz, about 60 KB a second. It begins with the first picture,
with silence in front if the sound starts later.

Browsers play sound only after a click, so the page starts silent and "Sound on" begins
again from the first picture. While the sound plays the pictures follow its clock. Measured
in headless Edge over 11 seconds and several rounds, with 15 pictures a second (each held
for 0.067 s): sound minus picture time was -0.01 to 0.07 s, so the right picture was up.
Correcting the sound towards the pictures instead, as first written, could leave them 0.1 s
apart. In a hidden or covered browser window the pictures nearly stop while the sound goes
on; measurements from there mean nothing.

## Scene-wide settings

`AddEnvelope` also takes names that belong to no item: `Background`, `MinimumFogDistance`,
`MaximumFogDistance`, `MinimumFogAmount`, `MaximumFogAmount`, `RadiosityIntensity`,
`DynamicRangeMin` and `DynamicRangeMax`. Each adds an envelope to the scene, and
`RemoveEnvelope` takes it away. `RadiosityMultiplier`, `CausticIntensity`,
`GlowIntensity`, `GlowRadius` and `ColorSaturation` did nothing. `FGImageDissolve` works
once there is a foreground image.

**Most of these are leftovers.** Rendering edited scene copies with `lwsn`:

| Scene line | Effect on the picture |
| --- | --- |
| `BackgroundColor` | none; the flat backdrop is `BackdropColor`, which turns black if given an envelope. `ZenithColor` ignores one |
| `FogType`, `FogMaxDistance`, `FogColor` ... | none |
| `RadiosityIntensity` | none, 0 and 5 look the same |
| `EnableCaustics`, `CausticIntensity` (1 and 9), `CausticAccuracy`, `CausticSoftness` | none, also with caustics on (below) |
| `GlowEffect`, `GlowIntensity`, `GlowRadius` | none; only scenes from older versions have them, and the Standard material has no glow input |
| `ColorSaturation`, `Saturation` | none; no scene has them |
| `FGDissolve` | works, also with an envelope, and without delay |
| `DynamicRangeLimit` | works, also with an envelope, while `LimitDynamicRange 1` is there |

The settings that count are inputs in two plug-in blocks every scene has:
`Plugin VolumeIntegratorHandler 1 VolumeIntegrator` ("Fog Type", "Min Distance", "Max
Distance", "Min Amount", "Max Amount", "Fog Color", "Use Backdrop Color") and `Plugin
GlobalIlluminationHandler 1 MonteCarlo` ("Intensity"; the second MonteCarlo block did
nothing). They have the format of surface node inputs, `Envelopes` block included.

- Fog keyed from 20 m to 8 m, blue to green, and amount 0 to 0.5, and radiosity intensity
  0 to 0.5: frames 0 and 30 were the same as renders with those plain values.
- Written into a scene copy and loaded, Layout kept them, and `lw_get_fog` followed.
- Fog needs `EnableVolumetric 1`, radiosity `RadiosityEnable0 1`.
- **Caustics** are the MonteCarlo block's "Caustics" (0 or 1), with radiosity on. A glass
  ball under a glowing box threw a bright spot on the floor with it and none without. With a
  distant light instead of the box the change was too small to tell.
- **The dissolve's envelope** is a scene line before `ForegroundKey`, which only a scene
  with a foreground image has; at 0 the line is left out. While it is animated
  `SetForegroundDissolve` opens "This option is currently controlled by an envelope" and
  Layout waits, so `lw_set_foreground_options` refuses it. The ring can't reach this
  envelope: it looks for channels in the items' groups only.
- The indentation of a value matters: a whole number written with less was ignored.
- **The dynamic range limits come one rendered frame late**, and for the first frame from the
  scene's current frame (seen in `lwsn`; Layout's own renders were not checked). Offline
  renders now set the current frame to their first frame, so that one is right.
- A load can drop a render buffer (`Reflection`) from the scene's list when no object is
  in it. With an object loaded the list came through whole. That is Layout's own doing.

Tools: `lw_set_fog`, `lw_set_scene_values`, `lw_get_scene_values`.

**The channel tree.** `LWChannelInfo().nextGroup(None, None)` works and lists the groups at
the top; the scene-wide envelopes are in the group `Global`. The crash in "LWChannelInfo
crash" came from an item ID in place of the parent group. Tried once in the ring, and
taken out again because the leftovers are not worth keying.

## Particles in snapshots

`lwsn` can't calculate particles, but it can draw them once Layout says where they are.
The ring command `get_particles <name or id>|<limit>` reads an object's living particles at
the current frame through `LWPSysFuncs`, the way LightWave's own example does. For every
frame to be drawn the server goes there, reads each enabled `FX_Emitter`, and writes one
extra object into the render copy: a ball per particle, moved by a point cache (MD_Plug, as
for cloth). Balls not in use at a frame are shrunk to nothing. The playhead is put back.

Confirmed live on an emitter null (30 a second, 30 fps):

- Positions are world coordinates. They follow a moved, turned and scaled emitter, with
  `world_coordinates` on or off, so nothing has to be converted.
- With velocity (1, 5, 0) and gravity -9.8 the first particle was exactly 1 m along x after
  a second, and in y within 0.05 m of the free fall formula.
- A snapshot shows the same arc as Layout's own viewport, compared by eye.
- An emitter moved without `lw_calculate_fx` gives positions that are near but not right
  (-1.76 m where a calculation gave -1.98 m).
- Sizes: the emitter always hands out a size, and it is 1.0 when `output_size` is off. The
  size is used as the ball's radius only with `output_size` on, which matches the spheres
  `show_size` draws. Otherwise the balls are 0.7% of the picture's width at their distance.

Limits:

- Plain white balls, whatever the particles are meant to look like (HyperVoxels, sprites).
- At most 1,000 balls a picture, evenly picked; the reply says so. For an animation the
  pick changes as the number alive changes, so single balls can seem to jump.
- Reading takes about a second per frame. A 16 frame preview took 27 s.
- `FX_Emitter` only. Particles from other plug-ins were not tried. Items linked to a
  particle: "Hard bodies and FX_Link in snapshots".

Tool: `lw_get_particles`.

## Hard bodies and FX_Link in snapshots

**Hard bodies** (`FX_Break`) already came out right, by the route cloth uses. A brick that
fell on a collision plane was drawn tilted on the ground at frame 20, where Layout had it.

**FX_Link** is a motion plug-in: it puts a whole item on one particle of an emitter. Its
line is ` LINK <particle> <emitter id> ...`; applied without its panel it takes the first
emitter and the next free particle number. `lwsn` ignores it, so the item was drawn at its
keyed place. Now the item's nine channels are read from Layout at every frame drawn
(`get_transform`, relative to the parent) and written into the render copy as linear keys,
and all motion plug-ins of that item are switched off there. `FX_CLink` and `FX_Motion` go
the same way, and so do lights and cameras. The reply lists the items as `fx_motions`.

Confirmed live:

- Without a parent, a linked box is exactly on its particle at every frame.
- Under a moved, turned and scaled parent, Layout itself holds the item somewhat off its
  particle. The snapshot has the box where Layout has it: its middle was within half a
  pixel of the projected position at frames 10 and 25.
- A linked light follows its particle in Layout; its light was not compared in a picture.
  A linked camera was not tried.
- `FX_CLink` on a child of a linked item, and `FX_Motion` with its defaults, moved nothing.

**FX_MetaLink** on an object parented to a cloth follows the cloth (box and sheet both from
1.2 m to -0.582 m by frame 20). Under a hard body it does nothing. It is exported and drawn
like cloth now. **FX_HardLink** is treated the same way; it needs a cloth too ("FX_HardLink").

**Do not change the number in FX_HardLink's second line.** It is a count, not an item id.
268,435,456 there kept Layout busy for about 8 minutes on a load (20 million took 37 s in
`lwsn`). While Layout is stuck like that the commands are held: a scene copy that was given up on then
opens "Can't open scene file", because its folder is gone. OK closes it.

## Texture layers

Color Layer, Scalar Layer and Bump Layer nodes hold the layered textures of older versions.
`lw_get_node_values` answers for them with `layers`, the lowest first. They sit in the saved
graph at `{ Data { Texture { Texture { TextureBlock`, one `{ Texture` block per layer, in the
same form scene files use for textures of lights, volumetrics and displacements. Only the
server changed (`lw_mcp_nodevalues.layers`).

| Line | Values |
|---|---|
| `Opacity { <blend> <opacity> <curves> }` | 0 normal, 1 subtractive, 2 difference, 3 multiply, 4 divide, 5 alpha, 6 texture displacement, 7 additive |
| `Projection` | 0 planar, 1 cylindrical, 2 spherical, 3 cubic, 4 front, 5 UV (`VertexMap "<name>"`) |
| `WrapOptions <width> <height>` | 0 reset, 1 repeat, 2 mirror, 3 edge |
| `Falloff { <shape> <x y z> <curves> }` | 0 cubic, 1 spherical, 2 linear X, 3 linear Y, 4 linear Z |
| `Axis` | 0 X, 1 Y, 2 Z |
| `KeyFloats` | position, red, green, blue, alpha for each key |
| `KeyInts` | the way to that key from the one before: 0 spline, 1 linear, 2 stepped |
| `Func { "<pattern>" <numbers> }` | depends on the pattern |

Seen in renders of a Color Layer wired to a color input, with a layer of (0.3, 0.5, 0.9) at
50% over (0.6, 0.4, 0.2): normal, difference and additive gave exactly the expected mix.
Subtractive gave half of one minus half of the other, and texture displacement left a flat
color alone. Multiply, divide and alpha changed the color, but not by a plain formula. Also
seen: planar, cylindrical, spherical and cubic, all four wraps, the three linear falloffs
and the three gradient shapes. Cubic and spherical falloff, front projection and the look
of a UV layer are from the format's known order, not told apart in a picture.

- **Pattern settings** are named for LightWave's own patterns. The names come from the order
  in `gcore.dll`, and their number fits what files hold. Grid's line thickness and Dots'
  diameter were measured in renders (dots of 0.5 and 0.9 covered 18% and 62% of a face, by
  the circle's area 20% and 64%); the others were not checked. Honeycomb and plug-in patterns (`dented`, `puffyClouds`...) give the bare lines.
- **Tried on real files:** of 300 different layers in 374 scenes, 299 were read. The other
  has `1.#INF` as a key color in the file, and comes back as `unsupported`.
- LightWave keeps an animated value as `<numbers> <count> { Envelope }`..., without the
  VariantParameter block that nodes use.

**Changing them:** `lw_set_texture_layer`, `lw_add_texture_layer` and
`lw_remove_texture_layer` edit the exported graph line by line, load it and compare every
layer with what was meant. Tried live: every setting, all 13 patterns offered, a layer
added under the others, removing one, and a render before and after.

- **Indentation counts here too.** Layers written without it were skipped, and the surface
  lost its wiring. The tools indent by depth.
- **A reference object is lost on import**, whatever the text says (name, name with number,
  or `RefObjectID`), in the binary form too, and even when nothing in the graph was changed
  (tried with a copy of a real model, whose graph has `RefObject "<name>"` and
  `RefObjectID 10000000`). So it can't be set, and every tool that loads a graph refuses one
  that has a reference object: the server's `_node_graph` and the ring's `_load_graph_file`.
- **Raw bytes.** A classic surface with shaders exports as a Standard node whose text holds
  bytes that aren't UTF-8. Server and ring carry them through as they are; reading such a
  graph used to fail. Its values are in a `StandardAttributes` block, not `Attributes`.
- Tried on a copy of a real ship (11 surfaces, 5 with a Color Layer): loading a graph back
  unchanged gave no difference, a new opacity changed one line, and a layer added and
  removed gave the first graph and picture again.
- Layers are numbered in their header (`"(-128)"`, `"(-112)"`...), written anew each time.
- Patterns are three-dimensional: a Grid on a box whose face lies in a grid line is all
  line. Move the layer or change its size.
- Animated values are refused, not edited. A new pattern name is taken only from the list,
  because an unknown node type hung Layout and an unknown pattern was not risked.
- `Color Layer` was missing from the list of node types `lw_add_node` offers.

## Trial on real scenes

Dec 31 2026: self-contained copies of two real scenes, one with a textured object, 6
lights and 7 cameras, one with 4 object files (8 layers) and 30 bones. Loaded, read with
every `lw_get_*` tool, changed (light, camera, target, keys, bones, parent, materials, a
texture layer) and pictured. What came out of it:

- **Shared names.** Layout shows items that share a name as "Camera (1)", "Camera (2)" in
  scene order, the scene file says "Camera" for each. `lw_snapshot` and the lens flare tools
  compared with the file and found nothing. `lw_mcp_snapshot.numbered` now gives the
  names Layout shows. Checked live with a snapshot through "Camera (3)".
- **"Not found"** answers list the names there are (`available`, 40 at most). Many tools
  have a default name such as "Light" that a real scene doesn't have. `lw_get_transform`
  has no default any more.
- **`lw_load_scene`** used to send LoadScene and say so, whatever happened. It now looks for
  the objects and their pictures first and loads nothing when one is missing, waits for the
  scene, and lists the items. Checked live: a missing object, a scene relative to its project
  (refused with the folder's name) and full paths (7 s, no window, Content Directory
  unchanged). Switching with `change_content_directory=True` and `attended=True` have unit
  tests only.
- **`lw_list_surfaces`** is new: nothing listed the surfaces of a scene. It reads the object
  files.
- **Keys on driven channels.** A key on a bone under IK was reported as made, and the bone
  read back turned for a moment, but the cable didn't move. `lw_set_keyframe` now warns and
  names the channels. Keying the IK goal bent the cable, in `lw_get_bounds` and the snapshot.

**Crashes, not solved.** Layout crashed three times with the textured scene, each time after
several node graphs had been loaded or changed, around the next command that selected or
saved something:

| Fault | Called from |
|---|---|
| `shadingsys.dll+0x1599d0`, read of 0x10 | `hwrender.dll`, on a thread that also has Layout.exe on its stack |
| `tools.dll+0xa56c7`, read of 0x1027 | `shadingsys.dll+0x159a2f`, `hwrender.dll`, on a worker thread (`tbb.dll`) |
| `python27.dll+0xae5da`, write to 0x18 | `_pcore.pyd`, `pcore_adapter.dll`: the fault in "lw_set_surface without the crash" |

The first two look like the textured viewport drawing a surface whose nodes had just been
replaced; that is a reading of the stacks, not confirmed. The third shows that this Python
fault doesn't need `setFlt`. The third came in the second round of a script of quick
reloads and changes. In a later session the same script ran 10 rounds without a crash, 7
with a short wait around each graph load and 4 with a forced redraw after each. So neither a
trigger nor a cure is known, and no wait was added. The first two were solved on Jan 1 2027: see
"Crashes after loading a node graph".

A test script that moves the Content Directory itself must use `_write_content_record`: one
didn't, and the crash left the user's setting on a test folder until it was put back.

After a restart, once the Command Port is on and `lw_mcp_ring.py` was added through Add
Plugins, `ActivateMaster LW_MCP_Ring4` sent from outside brings the ring up.

## Trial on a heavy scene

Dec 31 2026: a self-contained copy of a real scene with 260 objects, 17 lights, 13 cameras,
120 bones and 345 MB of object files and pictures.

- **Loading takes 37 seconds**, and Layout reports the new file name long before its items
  are there. Tools that load a scene went on while it was still loading. They now wait until
  the "Loading Scene" window is gone and the items are there (`_wait_until_loaded`).
- **Item IDs are hexadecimal.** The eleventh object is `1000000a`; tools that take an ID only
  knew digits. Checked live with a key on `1000001a`. The ring's own reads took names
  only; see "Reading items by ID".
- **UDIM pictures** were not among the pictures `lw_load_scene` checks for, so Layout asked
  for the file. They are now.
- **Pictures of the scene.** A 480 pixel snapshot took 152 seconds, 102 of them rendering,
  nearly all for radiosity. `quick=True` in `lw_snapshot` and `lw_preview_animation` leaves
  that out and takes at most 4 samples: 5 seconds of rendering, 50 to 70 in all, most of it
  loading the scene. Glow and light are weaker, places and shapes the same.
- **A reload put wrong pictures on materials.** `lw_set_fog` with two unsaved material changes
  reloaded the scene and said CHANGES LOST. Both changes were there, but layers without a
  picture had been given one. The binary node graph has a picture as its number in the scene's
  list, other after each load, and LightWave loads number 0 as some picture. Now only the
  surfaces that differ are loaded again: first as text, which has the names, to learn the new
  numbers, then the exact binary with those (0xFFFF, a number no picture has, for none).
  Objects are compared by content, as the picture list and a few extra plain settings change
  with every load. Checked live: both changes back, the pictures of eight surfaces and all 290
  items as before. The whole call takes 90 seconds, 35 of them loading.
- **Tests looked at the real window list** and failed while Layout was loading. They no
  longer do (`no_open_windows` in `tests/conftest.py`).

## Reading items by ID

Dec 31 2026. The ring found items by name only (bones also by ID), so an ID that the writing
tools take could not be read back. `_find_item` now takes both, and the answers give the
item's name. Two more things changed with it:

- **Each reader looks among its own kind only.** Before, an object called "Lamp" was handed
  to `LWLightInfo` when the light "Lamp" was asked for. Whether that has ever crashed
  Layout is not known.
- **What is looked up in a scene file** (`lw_get_lens_flare`, `camera=` in the snapshots) goes
  through `_shown_name` in the server, which asks the ring for the ID's name.

Checked live on the empty scene and the heavy copy: 18 reading tools gave the same answer by
ID and by name for an object, lights and cameras that share names, and refused IDs of another
kind. IDs do not follow the order in the file: there the first light, "Light (1)", is
`20000005`.

**Writing by ID and by a shared name.** Eight places refused an ID because the ring could not
read it back (object, light and camera properties and switches, `lw_export_object`, the light
node tools). They take one now. Layout numbers only items of the same kind, so an object, a
light and a camera can all be called "Lamp", and the ring's lookup stops at the object:
`lw_set_light("Lamp")` selected the object and sent it the light command. Tools for one kind
now say so (`_resolve_item_id(..., kind="light")`): another kind's ID is refused, and a shared
name is looked up among the IDs that `lw_get_hierarchy` gives for every item since this
change. Tools for any item, such as `lw_set_keyframe`, still take the first item of a name,
objects first; give them the ID.

Checked live with three items called "Lamp": each tool changed the right one, by ID and by
name, and was refused with another kind's ID.

## Faster settings changes

Dec 31 2026. `lw_set_fog` on the heavy copy, with two unsaved material changes, took 90
seconds; 35 of them were LightWave loading the scene. It takes 67 now:

- **The server looked for the ring's answer every 0.1 seconds**, and the ring answers in
  about 2 ms. It looks every 5 ms now, which helps every reading tool: 1,950 questions in 20
  seconds, none wrong or missing. Answers are told apart by the file's ID too
  (`_file_version`), as two can carry the same time. The commands that change nodes keep the
  slower pace, because the unsolved crashes followed quick runs of those.
- **Objects that are as their files say are copied once, not twice**, and their nodes are not
  exported: a reload can't lose anything of them (`same_as_file`). The 287 MB object in this
  scene takes LightWave 11 seconds to write. The subdivision levels in the copy differ from
  the file and are left out of the comparison: all 78 went from 2 to 3, the scene's
  `SubPatchLevel 3 3`.

Objects with textures are always copied twice, since LightWave writes their nodes back a
little differently. What is left is mostly LightWave's own: the load, and one copy of each
object. That copy can't be skipped, as nothing else tells whether an object has unsaved
changes.

Checked live: both material changes back, the pictures of eight surfaces, all 290 items and
the folder settings as before.

## Loading a scene with its project folder

Dec 31 2026. First live test of `change_content_directory` and `attended` in `lw_load_scene`.
A scene in a `Scenes` folder loaded; one in another folder stopped at File Not Found, though
its files were in the Content Directory the tool had just set.

Whatever the Content Directory is, LightWave switches it while loading
(`UseContentDirAutodetect` was 1, the only setting tried): to the folder that holds the
nearest `Scenes` folder above the scene, in any case of letters, or else to the scene's own
folder. Seen for a scene in `Scenes`, in a folder below it, in a `Scenes` inside another one,
and in no `Scenes` at all, from Content Directories above, below and elsewhere.

**When LightWave switches by itself, it also moves the folder settings that lie inside the
old Content Directory**: Objects, Images and Hierarchies went from the user's project to the
test folder, and putting the Content Directory back leaves them there. The
`ContentDirectory` command alone moves nothing. Objects and Images can be set again by
command; Hierarchies can't, only in the config file while Layout is closed.

So the folder is now always set to the one LightWave would pick (`project_of`), and it has
nothing to switch:

- `lw_load_scene` refuses a scene whose files are relative to any other folder, and says
  which folder needs a `Scenes` folder. Before, a scene with full paths in `Scenes` was
  loaded with `Scenes` itself as the Content Directory, which could move Hierarchies.
- A settings change in a project that is itself inside a `Scenes` folder loads its copy from
  a `Scenes` folder in the project, made for the load if there is none.
- `attended=True` sets the folder before the load too. It is put back unless the scene's
  files are relative to it, and the answer says when it stays switched. It also waits for
  File Not Found and Loading Scene to close, as the scene has its name before that.

Checked live, with no folder setting moved: full paths, a project inside another one's
`Scenes`, `lw_set_fog` in that project, and an attended load answered with Load (the open
scene had unsaved changes) and No to All (a missing object).

The Animations folder moves too. `lw_get_content_directories` doesn't show that: compare
config files instead.

## Scenes from an older LightWave

Dec 31 2026. Test scenes written by `lw_save_scene_legacy` in formats 5 (9.5) and 3 (6.0),
loaded with `attended=True`:

- **No** to "Load Older Scene Version" loads the scene as it is, with its key and its object,
  from a full path and from one relative to the project. No folder setting moved and the
  file wasn't touched. `SaveSceneCopy` writes format 8 from then on, so reading and
  `lw_set_fog` work as usual.
- **Save replaces the old file with a format 8 one, without asking**, which an older
  LightWave can't read. `lw_save_scene` now refuses that unless `replace_older=True`.
- **Yes** asks for a folder, and LightWave's own Python plug-in (`package_scene.py`) copies
  the scene and its objects there, loads the copy and moves the Content Directory to it. The
  tool used to report that nothing was loaded; it now names the file that was opened.
- **Layout crashed within seconds of that, in the one try**, during the next tools:
  `python27.dll+0xae5da`, the unsolved fault above. The ring had been asked for the open
  scene every second while the other plug-in ran. Whether that is the cause is not known, but
  an attended load now leaves the ring alone while one of the windows is open. Not tried again.

## FX_HardLink

Dec 31 2026. It carries a detailed object on a simple one: each piece stays rigid and follows
one polygon of the object it is parented to. That one has to be moved by cloth dynamics; the
manual's example is a chain of 2-point polygons (LightWave 2019 manual, "FX Linker"). Under a
hard body it did nothing.

Its lines: `ver 3`, the number of links, one line per link (the polygon that piece follows,
from 0; -1 was seen in an extra entry with point sets), and the piece mode: 0 parts, 1 one
piece, 2 point set. With no links in the file, the calculation finds the nearest ones and fills
them in.

**Never add it with `ApplyServer`.** The number of links then starts as whatever memory held.
-10987428 did no harm; 385193320 made Layout write that many lines at a save: a 1.1 GB scene
file, more than a minute, and "Can't open scene file" from the saves that had been given up on
meanwhile. Every save would do it again. So `lw_apply_plugin` writes the block into a scene copy
with 0 links and loads that, and `lw_set_plugin_settings` refuses another number.

Confirmed live with four boxes on a chain of four lines, pinned at one end, 40 frames:

- Parts: each box's middle was on its line's middle at frames 0, 10, 20 and 40, turned with it.
- One piece: all four stayed in a row, on the third line. Point set: each pair moved as one.
- Links 3, 2, 1, 0 written with `lw_set_plugin_settings` were kept by the calculation, and the
  boxes followed those lines.
- A snapshot of frame 20 shows the boxes on the chain.

Changing the piece mode (`lw_set_fx_settings`, kind `hardlink`) empties the links. Loading the
scene again drops the calculated motion, as with the other FX plug-ins: calculate after the
last change.

On a cloth with surfaces (Dec 31 2026): a cape of 8 by 8 polygons, 1.6 m wide, with four
separate plates, two small ones on one polygon each, one over a corner between polygons and one
covering several.

- Square polygons pinned along an edge, and triangles pinned at two corners in a side wind, 30
  frames: every plate kept its size, its height above its polygon and its angle to it. The worst
  was 1.3 degrees, on the free corner of the squares, which were bent themselves by then.
- A subdivided cape: the links are to the finely divided surface as triangles (1152 at level 3),
  not to the cage, and the plates sat on that surface just as exactly.
- **The links are polygon numbers and outlive a change of the mesh.** Going from level 3 to 4
  and calculating again put the plates 0.2 to 0.95 m from their places, without a word from
  LightWave. Setting `piece_mode` again, the same one included, empties the links so that they
  are found again, and `lw_calculate_fx` says when it used links from before (`kept_links`).
- A rigid plate does not bend along, so a large one dips into the cloth where that curves.

## FX_MetaLink

Dec 31 2026. It bends a detailed object along with the cloth it is parented to. Saved as `ver 1`
and one number, the Smoothing box; there is no list of links in the file, before or after a
calculation, so it can't swell a scene as FX_HardLink does.

Confirmed live with a strap of 56 segments, 3 cm above a cape of 4 by 4 polygons hung by two
corners in a side wind, frames 15 and 30:

- On the 16 polygons themselves it kinks at their edges (24 degrees at worst) and its distance
  from the cloth runs from 0 to 5.7 cm. With the cape subdivided at level 3 that is 2.4 to
  3.6 cm and under 10 degrees. Smoothing makes a small difference: 7.9 against 9.1 degrees.
- **Its links are polygon numbers held in memory, and outlive a change of the cloth.** From
  level 3 to 5, and back from 5 to 3, a calculation tore the strap apart (1.4 m became 4 and 5.7 m).
  Adding FX_MetaLink_Morph after it was linked did the same (27 m). Switching it off and on does
  not help; loading the scene again does, and so does taking it off and putting it back, at once.
  `lw_calculate_fx` does the latter before each calculation. It leaves alone, and names in
  `old_metalinks`, one that would come back different: Smoothing off, a description, or another
  displacement plug-in after it.
- Adding a null or an object to the scene did not disturb it.
- It ignores the object's own morph. With **FX_MetaLink_Morph** (`ver 1` and the mode: 0 off,
  1 one time, 2 every time, which is how it starts) a morph of 10 cm put the strap 13 cm from
  the cloth in both modes.
- **What changes over time needs "every time".** Two bones in the strap, the second lifting its
  far half by 30 degrees until frame 15, put the far end 38 cm from the cloth at frame 15 both
  without a cloth and riding on it (22 cm at frame 8). A morph animated from 0 to 100% gave 3, 8.5
  and 13 cm at frames 0, 8 and 15. Both together add up, and a cape moved and turned by its own
  keys carries the strap along.
- "One time" keeps the shape the object has when it is linked: bones and an animated morph then
  stand still. That was the shape at the playhead, so `lw_calculate_fx` goes to the first frame
  before it refreshes the links.
- Not tried: waves and other displacement plug-ins.

**`lw_set_morph` did nothing visible until now.** The morph is a step of its own on the object,
`_Morphing`, and was off on the objects tried. The tool now switches it on. Amounts 0.5 and 1
moved a strap 5 and 10 cm towards a target 10 cm higher. The amount can be animated:
`lw_add_envelope(item, "MorphAmount")`, then `lw_set_envelope_key`.

## A cape on a character

Dec 31 2026. Whether the separate parts work together: a round body 1.6 m tall with two bones,
walking 1 m in 20 frames while the upper one bends forward 35 degrees; a cape of 10 by 14
polygons parented to the upper bone and pinned along its top; on it a strap with FX_MetaLink and
three plates with FX_HardLink. 40 frames, measured at 0, 10, 20, 30 and 40.

- An item parented to a bone by `lw_set_parent` stayed exactly where it was, with Layout's Parent
  in Place on, as it is here. Not tried with it off.
- The pinned edge was where the bone takes it at every frame, to the millimetre.
- No point of the cape was inside the body, which is collided with as its bones bend it. With
  `collision_detect` "none" 39 of 165 points were, up to 24 cm deep.
- The strap's distance from the cape stayed 2.6 to 3.3 cm (3 at rest), the plates' 2.8 to 3.3 cm,
  and the plates kept their shape.
- **Collision with a subdivided body**: type `object` is the cage. On a coarse six-sided one the
  cape stopped 1.4 to 3 cm short of the skin; with `object_subdiv` it came to 1 cm, as on a plain
  body. `object_advanced` was like `object`. None let it in.

The points were measured, not the middles of the polygons, and not every frame.

## A real character from an FBX file, and calculations that stopped early

Dec 31 2026. A character of 1.33 million polygons and 653 bones, rigged in Blender. Loaded as an
object it came in without bones, and measuring it kept Layout busy for minutes. A copy cut in
Blender to 92,266 polygons and the 73 bones that carry the mesh was loaded with `LoadScene`.

- **The importer** (joints as LightWave Bones, rotations baked, no scaling) writes a scene and an
  object into a folder beside the file and opens them. The bones sit on a null,
  `fbx_bone_hierarchy_standin`, and the mesh has `UseBonesFrom` it. Size, points and weight maps
  were right, and the bones bend the mesh. `LoadScene` opens two windows that need a click.
- **The cape**: 12 by 18 polygons parented to the upper chest bone, colliding with a closed shell of
  5,000 polygons made from the body and clothes, on the same bones. A 0.5 m step with a bend
  forward and one leg back, 30 frames, every third measured, points and polygon middles. With
  collision 1 of 463 was inside, at one frame, by 1 mm; without it up to 148, up to 9.7 cm deep.
  The pinned edge kept its place on the chest to 0.1 mm. Edges stretched up to 1.28 times.
- **Not tried**: collision with the hair or the arm cuffs, a fast movement, textures.

**FX stops at the furthest frame the playhead has been on**, whatever the scene's range is. The cape
stood still after frame 20, the last one visited, in a scene of 30 frames, and `lw_calculate_fx`
reported 0 to 30. Three runs predicted from this came out as expected (43 visited: still at 50; 70
visited: moving at 66, still at 74; 100 visited: moving at 97), and a range of 10 frames went on past
40 for the same reason. `lw_calculate_fx` now goes to the last frame, then the first, before it
starts. Results that were calculated before this may stop early: calculate them again.

## A stiffer cape, and arm cuffs to collide with

Jan 1 2027. The same character and cape. Spring and damping were chosen on the step without the
arms (30 frames), by how far the cloth's edges stretch:

| spring | viscosity | sub_structure | longest edge | 99% of edges under |
| --- | --- | --- | --- | --- |
| 2000 | 1 | 500 | 1.28 | 1.18 |
| 5000 | 1 | 500 | 1.21 | 1.11 |
| 5000 | 1 | 2000 | 2.24 | 1.13 |
| 10000 | 1 | 500 | 1.16 | 1.07 |
| 20000 | 1 | 500 | 1.58 | 1.07 |
| 10000 | 5 | 500 | 1.11 | 1.06 |
| 20000 | 10 | 500 | 1.10 | 1.04 |

Every third frame was measured; on all 31 the last one's longest edge was 1.16, and at two frames 2
and 3 of 463 points were in the body, by 3 mm at most. `hold_structure` 100 and
`stretch_limit_percent` 10 changed little.

Then the arms came down 45 degrees and swung 30 each way, 44 frames, every second one measured. The
cuffs are an object of their own, two closed shapes of 1,500 polygons on the forearm bones:

- Without `FX_Collision` on them up to 9 of 463 points were in the cuffs, up to 2.9 cm deep. With it,
  2 and 0.7 cm at a `collision_offset` of 0.01, none at 0.02.
- One point was 1.8 cm in the body in each of those runs: a pinned corner, 15 cm from the middle,
  which is where the shoulder joint is. With a top edge of 11 cm each way none was, and the longest
  edge was 1.11.
- **Disabling `FX_Collision` does nothing** to the calculation: every point came out the same. Taking
  the plug-in off is what stops it.


### The same movement, two and three times as fast

Jan 1 2027. The keys were moved closer together and eight frames added at the end. Every frame was
measured at 2 and 3 times the speed, every second one at normal speed. Longest edge, by the cloth's
`resolution`:

| speed | 0.01 | 0.005 | 0.0025 |
| --- | --- | --- | --- |
| normal | 1.11 | 1.37 | 1.62 |
| 2 times | 1.23 | 1.36 | not run |
| 3 times | 1.68 | 1.21 | 1.15 |

- No point was in the body or the cuffs, but for one by 1 mm at 3 times and 0.0025.
- **No value was best at every speed.** The long edges were few (8 of 462 at most over 1.15) and
  lasted a frame or a few, mostly at the cape's side and hem. Why finer is worse at normal speed is
  not known.
- At 3 times the speed the hem whips up to 22 cm in one frame as the leg kicks back. The points
  beside it move alike, so it is the cloth, not a fault.
- Layout crashed once while a run was set up (scene loaded, an object deleted, a cloth setting
  changed). The same steps one at a time went well, twice, so the cause is not known.

### Stiff hair over the cape

Jan 1 2027. The hair is 42 closed strands on the head bone, about 20 of them down the back, where the
cape is: 4 went through it at rest and 4 to 6 in every frame of the step with the arms. Measured as
strands with an edge through one of the cape's polygons, every second frame of 44.

- The strands behind the back were moved out by up to 12.5 cm in a copy of the mesh. None went
  through the cape at rest then, and one did in one frame of the movement.
- With `FX_Collision` on a slab of 508 polygons along their inner side, on the head bone as well, none
  did. Nothing was in the body or the cuffs. One edge was stretched to 1.54 in one frame, at the
  cape's side between a cuff and the slab; it was 1.11 without the slab.
- With the head turned 20 degrees each way none went through either, and the longest edge was 1.09.
  Up to 4 of the 1,347 lower hair points went into the body.
- An object file with a wrong chunk size opens "Error on object loading", and Layout crashed after
  its OK. Check a file that was made by hand before loading it.

**Not tried**: larger turns and a nod. Stiff strands swing with the head as one piece.

### Soft hair over the cape

Jan 1 2027. The 20 strands down the back, each following a guide on the head bone (`FX_MetaLink`);
the others stay stiff. Strands that lie close together are in 3 objects, so that none follows a
neighbour's guide. The step with the arms, the head turned 20 degrees each way.

- **Ribbons 1.8 cm wide as guides failed.** With `collision_detect` "all" they were flung up and
  crumpled. Taking `FX_Collision` off the body or off the cuffs left the first 8 frames the same, so
  they collide with themselves. Shortening them to start outside the scalp did not help, and a
  `collision_offset` of 2 to 8.5 mm only some. A time step of 0.002 was no better.
- With "none" they hung well, but up to 698 of the hair's points went into the body.
- `collision_detect` does not take the name of a collision object ("shell" came back as "none").
- **Chains of 2-point polygons work.** Spring 5000 stretched them by half; 60000 by 1 to 11 % on
  average. With a `collision_offset` of 1 cm up to 9 strands grazed the cape, which has `FX_Collision`
  too; with 2.5 cm, as thick as the strands, 1 to 3 did, in 6 of 23 frames. No hair was in the body, and
  the cape's longest edge was 1.13. One short piece of a strand was stretched to 2.17.
- With the head straight 1 to 3 strands did in 7 of 23 frames, none was in the body, and the cape's
  longest edge was 1.21.
- Calculating the same settings again gave slightly different hair.

**Not tried**: faster movement, larger turns and a nod.

### Soft hair at the sides and front

Jan 1 2027. The 22 strands that stayed stiff above stand out sideways, 30 to 80 cm long, and are styled
that way. Each got its own guide chain, fixed up to where it is 3 cm from the scalp. The same step with
the arms, the head turning about 19 degrees each way. The first three rows had all 22 chains in one
object, the others in 4; measured on the chains, every fourth frame.

| Settings (spring 60000, gravity -4) | Away from the styled shape at frame 44, mean / most | Nodes bent over 40 degrees, per frame |
|---|---|---|
| `hold_structure` 0, offset 2.5 cm | 19.5 / 85 cm: hangs down | not counted |
| `hold_structure` 500, offset 2.5 cm | 4.9 / 14 cm | 33 to 59 |
| `hold_structure` 5000, offset 2.5 cm | 2.2 / 8 cm | not counted |
| 500, `sub_structure` 5000, offset 2.5 cm | 4.9 / 12 cm | 23 to 39 |
| 500, `sub_structure` 5000, no collision | 5.1 / 13 cm | 0 to 12 |
| 500, `sub_structure` 5000, offset 1 cm | 5.0 / 12 cm | 0 to 16 |
| the same, viscosity 40 | 4.9 / 11 cm | 0 to 5 |

- **`hold_structure` keeps a styled shape.** At 0 the hair falls; higher values pull it back harder.
- **The kinks came from the strands pushing each other apart**: many lie closer together than the 2.5 cm
  offset. Without collision they were nearly gone, but up to 3 nodes went into the body.
- The last row, on the full character, in all 23 frames (every second): no side strand went through the
  cape, none was in the cuffs after frame 0, where 19 points are in them as modelled, and 23 to 25 points
  were in the body, 23 of them as modelled. The longest edge was 1.41. At most one of the 20 back strands
  grazed the cape, in 6 frames.

**Not tried**: faster movement, larger turns and a nod.

## Comparing with a picture

Jan 1 2027. `lw_compare_image` renders the scene like `lw_snapshot` and lays it beside and over a picture.

- **Windows reads the pictures** (WPF, started through PowerShell, about 0.4 s each), so nothing has to be
  installed and every format it can show works. Photos stored lying down are turned (tag 274). Large ones
  are halved step by step, as scaling in one go skips pixels.
- **The scene is rendered in the picture's shape**, by changing only the scene copy's `FrameSize`. The height
  of the view stays the same and its width changes: a 3:4 crop from the middle of a 4:3 render met the
  scene rendered at 3:4 with 100 and 89 (the picture's outlines, the scene's).
- **The outline score leaves out chance.** As a plain percentage two unrelated pictures reached 83, since busy
  ones meet everywhere; with chance taken off they get 0 to 1 and the same picture 100. The same character
  24 frames later in her walk got 69 and 56.
- Live on a scene of 24 items: 55 s, 24 of them the render.

## Model catalog

Jan 1 2027. `lw_catalog_objects` reads every object file of a folder and renders a picture of each current one,
without Layout. Tried on a real project: 489 objects, 1.2 GB, read in 5 s; 82 of them were current and got
pictures in about 3 minutes, three renderers at once. The project folder was the same afterwards, by name,
size and time of every file.

- **The renderer needs little of a scene file.** `picture_scene` writes one with a buffer list, the layers, two
  lights and a camera. `EndAttribute` must follow the `BufferList` block: without it the rest of the file is
  ignored without a word, and the picture is an empty sky.
- **A render without an output goes to the user's own output folder.** `lwsn` then uses `OutputDirectory` of the
  configuration and the name `Final_Render_000.png`. One trial scene without a buffer list replaced a picture of
  the user's that way, and it could not be brought back. `lw_mcp_snapshot.copy_config` now gives every render a
  configuration whose output folder is its own temporary one; the same scene then wrote there. Use it in trial
  scripts as well.
- **Layers need their place.** Without an `ObjectMotion` each layer is moved by its pivot and a model in parts
  falls in on itself. Put at its pivot's position, a layer is where it was modelled.
- The four views are frames 0 to 3 of one render, so an object is loaded once: 5 s, 15 s for 616,000 polygons.
- **Facing** comes from layers named front, back, rear, left and right: what has its left at -X faces +Z. When
  they contradict each other there is no guess. In this project all files that tell agreed, and the others got
  the same; the pictures showed it was right.
- **Versions**: `head_v023` and `head` are one family, and the file saved last is current. That was often the
  highest number and not the plain name, which was an early stage here.
- Polygons are counted from the surface tags, one each, and three files matched a count one by one.
- Image names are relative to the Content Directory, which can't be known from the file. The folders above the
  object are tried, and the one that fits is given as `content_directory`. Here it was two above the objects.

## Instances

Jan 1 2027. LightWave's own instancer, `InstanceGenerator` (class `InstancerHandler`, in `annex.dll`), sits on
an object and makes copies of others. No command sets it up, but a scene file holds all of it under plain names, so
`lw_add_instancer` and `lw_set_instancer` load an edited scene copy like `lw_set_plugin_settings`.
`lw_mcp_instances.py` has the text work. The ring does not list this class, so the tools read a saved copy.

The form of a source came from existing scenes: 111 instancers, all read and given back unchanged. What the
numbers mean was measured by rendering a small scene with `lwsn` once per setting:

| In the file | Meaning |
|---|---|
| `Type` | 0 item (one copy), 1 points, 2 polygons, 4 surface, 5 rectangular array, 6 ring, 7 motion path, 8 spline. 3 made nothing and is particles by elimination. |
| `...Mode` | 0 one value for all, 1 random between Min and Max for each copy (Scale, Stretch, Rotation, Offset) |
| `Stretch` | multiplies the scale by 1 + its value |
| `TransformMode` | 0 adds the original's own position, rotation and scale to each copy; 1, 2 and 3 all leave them out |
| `Alignment` | 1 stands copies along the surface normal; 2, 3 and 4 looked like 0 on a ball |
| `MaxPoints`, `MaxPolygons` | in spite of the names, switches: 1 is one copy on each, 0 takes the first `Instances` |
| `SurfaceType`, `Relax` | 1 spaces copies evenly, in `Relax` rounds; 0 is random and ignores `Relax` |
| `RadialOffset` | height of the whole turn, shared out over the copies. The end angle itself stays free. |
| `PathDistances` | seconds of the object's motion between copies |
| `UseTime`, `Follow` | 1 1 trails behind the object, 1 0 runs ahead of it, 0 0 stays at the path's start |
| `InstanceSeed` | LightWave's start at 268435456; the tools count from there |

- **Two surface names must share a line**: `SurfaceCount 2`, then `SurfaceName "a" "b"`, which is also how
  Layout writes it. A `SurfaceName` line for each hung the renderer.
- A surface name the object doesn't have gives no copies and no message, so the tools check it first.
- **Hiding an original:** `UnseenByCamera` hides its copies as well. `ItemActive 0` hides only the original.
- A null can hold a grid or a ring. Points, polygons and surface need a mesh.
- Copies of an object on itself, or in a circle through others, are refused untried.
- 200,000 cones on a plate rendered in under 10 seconds at draft quality. In the viewport more than 10,000 copies
  are not drawn unless asked.
- Live in Layout: all six kinds added and read back, changing, removing, one and two surfaces, and a picture of a
  surface with two sources and a rising ring. What each kind looks like was checked in `lwsn` renders.
- **Not understood yet:** a target to face (`TargetItem`: an id, and a name, both did nothing), the spline kind (a
  curve object and a null with child nulls both gave nothing, though a sample scene uses one), particles.

## Material from texture maps

Jan 1 2027. `lw_find_texture_maps` reads the file names of a folder, `lw_set_texture_maps` turns them into a
surface's node graph in one load. `lw_mcp_maps.py` has the names, the graph and the blank check. The wiring is
the one found in a real project: color times occlusion, `Luma` of roughness and metallic, a NormalMap node, `Bump` of
height. Checked against it: a copy of that object without its nodes got the tool's material and rendered the
same in every pixel (480 x 360, with the surface option below equal).

| In the graph's text | Meaning |
|---|---|
| `{ Clip { UDIM "<path>.1001.png" 10 } }` | every tile as one picture, 10 tiles in a row; one file is `{ Still "<path>" }` |
| `Color_Space_RGB 0 <n>` after `Flags` | the picture's own color space: 0 linear, 1 sRGB. Without it the setting for files counts. |
| `InvertY 1` of a NormalMap | for a DirectX map. Green up (OpenGL) is right as it is. |
| `InvertColor 1` of an Image | gloss to roughness, opacity to `Clip` or `Transparency` |

- **`Clip` of the Surface node cuts away what is white**, from 0.5 up. Where a tile has no picture nothing is cut.
  Other maps are black there, which the tool warns of.
- **The Multiply node is stored as `Vec Mul`.** Sent as `Multiply` it hung Layout at "Plug-in Missing", as noted under light nodes
  already. `_TYPES` in the module holds all types it can send, and a test compares them with `_NODE_TYPES`.
- **A picture that is loaded already is not loaded again**: the color space it has stays, and a tile set is used for
  a request of one tile. The reverse works. Maps are marked linear, which changes nothing while all
  color spaces are Linear. A color map keeps the setting for files.
- **Glossy Reflections** is a surface option outside the node graph. It is off in LWO2 objects, and in surfaces LightWave
  converted from them. Then a perfect material reflects nothing without radiosity. No command for it was
  found, so the tool reads it from the object file and says so.
- **Blank maps** (metallic or emissive black, occlusion or opacity white, height or normal even) are left out. Windows
  reads every pixel in full size: 15 pictures of 2048 x 2048 and the material took 3 s. Formats it can't read, such as EXR, count as not blank.
- **The UV map** is the one the surface's points are in. Of 219 surfaces with a choice in real objects the
  first guess was the map in use for 213. The other 6 were in two maps, and there the tool asks.
- The order of wires in the text is LightWave's own, so `_load_node_graph` now compares them without order.
- Not tried: EXR maps, tiles beyond 1010, tiles named u1_v1.

### Height maps that move the surface

Jan 1 2027. `displace` and `displace_zero` of `lw_set_texture_maps`. Measured with `lw_get_bounds` on a grid of 3600 polygons, with
a map of black, mid grey and white:

| Wiring | Object switch on, distance 0.3 |
|---|---|
| `Luma` of the picture to `Displacement` of the Surface node | white moves 0.3 m along the normal, grey half of it, black stays |
| `Bump` to the shader, or to the Surface node (seen in renders) | nothing moves, only the shading changes |

- **The switch** is the object's: `BumpDisplacement` (the `bump_enable` flag) and `BumpDisplacementDistance`. In the scene that is
  `_SurfaceDisplacement` with `BumpDistance`, and no `PluginEnabled 0` after it. Distance 0 moves nothing.
- **One distance counts for all surfaces of an object**, so one in use is kept, and a `Vec Mul` node gives this surface its own
  amount. A `Vec Add` node sets the grey that stays. Both pass a single number on exactly.
- **Order:** the switch first, then the nodes. Layout works out the new shape when the nodes change or the frame does, not
  when the switch or the distance does.
- **Copies and layers** each have their own switch. `lw_list_surfaces` names the first object of a file only, so the
  objects come from the scene text, and only layers with the surface are switched.
- **Only points move.** 16 plain polygons just dent; 16 subpatches follow the map, the finer the higher the render level. The
  tool warns below 1000 plain polygons.
- 16-bit PNG keeps its steps: 128 of 65535 moved by exactly its share, which 8 bits can't hold. Tile sets work too.
- It survives saving and loading, and shows in snapshots.
- Not tried: a surface on top of bones or cloth, polygons that don't share their points (they could come apart at the edges).

## Crashes after loading a node graph

Jan 1 2027. **Loading a node graph frees the surface's pictures without telling the viewport.** A viewport in
Textured Shaded Solid goes on drawing them: a wrong, dimmed or black picture at first, a crash soon after. Every tool that
changes nodes loads a graph, so the crash came with whatever was sent next: a selection, a frame change,
`SaveObjectCopy` after normal maps were added to a 62 MB object.

| Loop on a small plate with a picture | Result |
|---|---|
| textured view: load the same graph, redraw | crash in round 3 |
| the same, the object set to plain shaded while loading | crash in round 7, on going back to textured |
| plain shaded view | 13 rounds, no crash |
| textured view, load and announce in one plug-in call | 39 rounds, no crash, right picture each time |
| the real tools with the fix, with object saves in between | 10 rounds, no crash |

- **The cure:** `LWSurfaceFuncs.setInt` of `Sidedness` to the value it has. LightWave then announces the surface as
  changed and the viewport builds it anew. Pictures set by a tool now show at once.
- **Where it runs:** in `LW_MCP_Graph`, a generic plug-in in `lw_mcp_ring.py`, not in the ring. `setFlt` announces the
  same way and crashed Layout from the ring every time ("lw_set_surface without the crash"); `setInt` was not tried there.
  The server writes `_mcp_graph_request.json` and sends `Generic_LW_MCP_Graph`; the plug-in loads the graph, announces it and
  answers, before anything can redraw. The server asks the ring for `graph_ready` first, because Layout opens an
  Error window at a command it doesn't know. While that is open no command runs, though the ring still answers.
- **Which crashes this was:** the dumps of Dec 31 (`shadingsys.dll+0x1599d0`, `tools.dll+0xa56c7`) and the one made on purpose
  are in `ImageMap_InitGL`, called from `hwrender.dll`. The `SaveObjectCopy` one is in `gcore.dll` `TxtrIMapClip`, with the same
  `hwrender.dll` calls further up. Its steps, repeated with the fix on the same object, ran clean in the one try.
- Not this: `python27.dll+0xae5da`, which has no drawing code in its stack. The call that set it off is removed
  ("The crash was not the undo"); why it fails inside LightWave is not known.
- These did not refresh the picture: `Redraw`, `RedrawNow`, `Refresh`, `RefreshNow`, a frame change, another view layout.
- **The ring loads by command** once the Command Port is on: `RemoveMaster LW_MCP_Ring4`, `AddPlugins <file>`,
  `ActivateMasterUnique LW_MCP_Ring4`. Without the first, a listener left from an earlier session can block the file
  ("could not be added").

## Pictures of Image and NormalMap nodes

Jan 1 2027. `lw_set_node_input` already set a single picture on a NormalMap node. New:

- **Tile sets** read and set as `rock_Normal.<UDIM>.png`, on both nodes. The first tile found goes in the graph.
- **A normal map is marked linear** (`Color_Space_RGB 0 0`) and loaded with the graph, as `LoadClip` would give it the color
  space for files first. Another picture keeps the linear mark of the one it replaces.
- LightWave answers a request for one tile with the loaded set. The tool then puts the old picture back and says so.

## Placing by view

Jan 1 2027. `lw_locate_in_view`, `lw_place_in_view` and `lw_fit_camera`; the maths is in `lw_mcp_view.py`, the read is
`get_placement` in the ring.

**What LightWave gives.** `LWIP_RIGHT`, `LWIP_UP` and `LWIP_FORWARD` are an item's own axes as they are in the world, with all
parents and scales in them. The `LWIP_W_` ones are the inverse of that, not the world's. A child stands at its parent's
`W_POSITION` plus the parent's axes times (its position - the parent's pivot); a turned pivot changes nothing. So a move in the
world, put into the parent's axes, is a change of `Position`, and the pivot doesn't matter.

**The picture.** `fovAngles` are the full angles across and down, with the picture's shape and the pixel aspect in them. Under
a parent scaled unevenly the camera's axes are skewed. Four ways of reading them were compared with a render: LightWave keeps the
way ahead and squares the picture up from the up axis (edges .081 .350 .124 .384 worked out, .081 .350 .125 .383 drawn).

**Camera types.** `LWItemInfo.server(camera, "CameraHandler", 1)` names it. `fovAngles` answers for an orthographic camera as well,
where it means nothing, so only Perspective and Classic are taken.

**Checked against renders** (red box, edges found in the pixels, all within .003 of the picture): turned and banked camera; item
under a turned, unevenly scaled parent with a moved pivot; camera under such a parent; 600 x 900; pixels twice as wide; on the
ground (`min y` 0); a fit over 31 frames of a turning, travelling item, which touched both sides in the first and last frame.

**How it behaves.**

- An item that stands still has its own keys changed. A new key at another frame would have made it move.
- The fit uses the real points and is exact: opposite edges of the picture are planes, and the camera stands where they meet.
- A camera on the targeting controller only goes along its line of sight, and not past the target, where it would turn round.
- Over a range the camera must stand still. The playhead goes through once: each step redraws, about a second in
  textured view. 7 frames of one object took 28 s with three passes and 14 s with one.
- Positions are read back. An item that isn't where it was sent (dynamics, a motion plug-in) is an error.

**Not tried:** limited region, overscan, a parent with negative scale, instances (they aren't counted), FX objects.

## Standing on objects

Jan 1 2027. `lw_stand_on`, and `on=` of `lw_place_in_view`; the maths is in `lw_mcp_contact.py`. Both shapes are read from
`SaveTransformed` files as polygons, so height maps, subpatches and deformation are in them.

- **First contact.** Two shapes coming together straight down touch first at a point of one of them or where two
  edges cross. All those places are looked at, and the highest decides. Against sampling on 8 random landscapes with turned boxes it was
  never lower and at most .02 m higher, which is the sampling's own step.
- **A spot in the picture** is the first face the line of sight meets from its front. Faces seen from behind aren't drawn, so they
  count only when there is nothing else; a double-sided surface can therefore be missed.
- **Ceilings:** only ground lower than a limit counts. By view that is the spot plus the item's height.
- **Flush against a wall** the wall would count as ground. The shape is taken .01 % narrower for that. On stairs in Layout: a box as
  deep as the tread stayed on it, and 1 cm further in it came to stand on the next step.
- Measured again in Layout afterwards, the gap left was 0.00000 m on a height map of 62,500 polygons, turned, tilted and
  scaled, on stairs, and on subpatches. Reading, working out and keying took 5 s there.
- On a slope an item stands on one point and looks as if it floats at the other end. `anchor="base"` puts the middle of its
  underside on the spot instead, which sinks the uphill side.
- **Not tried:** objects moved by FX, instances.

### Tilting to the ground

Jan 2 2027. `tilt=True` of both tools. The item settles to where the middle of its base is as low as it gets, over the same place:
any lean from there would lift it. Copying the slope at one spot instead would leave corners in the air. Each step leans it as the
contacts ask for, or a part of that if the whole doesn't bring it lower; where no lean does, it rests.

- **The weight is at the middle of the base**, not of the body. With the body's middle 25 of 60 random boxes on steep bumps fell
  over, which is right for a tall box and not what placing a thing is for. With the base's all 60 came to rest.
- **Contacts slide.** A leaning body also moves sideways at a contact, by how far that is above or below the base, and on a slope this
  lifts it or lets it down. The first version left that out and took every lean in full. It then swung between two places in smooth
  valleys: 23 of 81 spots on waves were given up as "rolls on and on". Contacts met on a lean that failed are
  remembered for the next, or it creeps along a crease for ever. Now all 243 tried come to rest, as do the 60 boxes.
- **The base is a spot of the item**, found in its own axes. In the world's axes the middle of a leaning box is not that of its base, so
  a second run settled differently and could report a fall over an edge that wasn't there.
- **Over an edge**, with its middle held on one side only, it is left untilted and the reply says so.
- **Heading, pitch and bank:** an item's axes in the world are its parent's, turned by the pivot's rotation, turned by its own
  (measured with three rotations). An unevenly scaled parent skews what is turned in it, so that is refused.
- The turn is the smallest one, so the heading stays about the same. The middle of the base stays over the same place.
- Measured again in Layout: no gap on the height map, also in a turned, scaled parent and with a moved, turned pivot. It mostly touches
  in three places or more; where it is just balanced, two are enough.

### Following the ground

Jan 2 2027. `lw_follow_ground` keys the height, and with `tilt` the lean, of an item that already moves, every few frames.

- **The way is read without the playhead**: `get_path` of the ring gives an item's place and axes at any frames, 300 of them in
  0.07 s, the same numbers as with the playhead there. Going to each frame redraws, about a second each.
- **Shape and ground are looked at three times** (first, middle, last frame). If both stay the same the rest is calculated; if not, each
  key is looked at.
- **The keys are written as a motion file** and loaded with LoadMotion, as in lw_set_curve, then read back. If the item isn't where it
  should be, the old motion is loaded again.
- **Pitch and bank only:** they can lean an item any way, so its heading keys stay. Each key starts from level, so that a second run
  gives the same result (measured: 0.00000 m and 0.0000 degrees apart). A model that stands by a pitch of 90 degrees has no such
  heading; all three are keyed then.
- `between_keys` comes from up to 150 of the frames between keys. Measured with the playhead there: the same to 0.2 mm.
- Measured in Layout with the playhead at the keys: no gap on the height map, on stairs under a roof, and in a moving, turned, scaled parent
  with a turned pivot. 11 keys with tilt on 62,500 polygons take 17 to 20 seconds.
- Not tried: a character that changes its shape and ground that moves were tested without LightWave only; objects moved by FX and
  instances not at all.
- **Once a picture was wrong:** a lw_snapshot of frame 17 showed no box and a large dark patch, with keys and place correct. It did not
  happen again in 13 more, among them the same steps from a fresh scene. Cause unknown.

**A message that is too long closes the Command Port.** 5,600 bytes for the ring did it: Layout ran on, its title still showed the port, and
only `lw_enable_command_port.py` or a restart brings it back. The ring itself reads at most 256 bytes. `_SettlingLayout` now sends at
most 255 bytes to the ring and 1,000 to Layout, and says so instead. Where between 1,000 and 5,600 the limit lies was not tried.
