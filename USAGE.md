# Using the connector

Every tool the connector offers, an example workflow, how it talks to
LightWave, and detailed notes on each tool's behaviour and caveats. For
installation and setup, see [GETTING_STARTED.md](GETTING_STARTED.md).

## Available Tools

**Connection & diagnostics**

| Tool | Description |
| --- | --- |
| `lw_ping()` | Round-trip check that the read path (`LWComRing`) is alive. |
| `lw_run_command(command, args=)` | Send any of the ~800 native Layout commands directly - generic passthrough. |
| `modeler_run_command(command, args=)` | Send any native Modeler command directly, over Modeler's own Command Port. |
| `modeler_ping()` | Always times out - Modeler has no working read path (confirmed dead end). |
| `modeler_get_object_info()` | Always times out - same Modeler read-path limitation. |

**Scene management**

| Tool | Description |
| --- | --- |
| `lw_get_scene_info()` | Get the current scene's name, filename, and full item list. |
| `lw_create_null(name=)` | Create a Null item in the current scene. |
| `lw_load_object(filename)` | Load a real mesh object (`.lwo`) into the scene. |
| `lw_save_object(name, filename)` | Save one object to its own file. |
| `lw_save_scene_as(filename)` | Save the current scene to a file. |
| `lw_save_scene_copy(filename, overwrite=)` | Save a copy of the scene without changing which file is current; checks the file appeared. |
| `lw_save_scene_legacy(filename, version, overwrite=)` | Save the scene in an old format (4.0, 5.6, 6.0, 9.2 or 9.5). |
| `lw_save_scene(replace_older=)` | Save the scene to its own file (refuses an unnamed scene). A file from an older LightWave is only replaced when asked, because older versions can't read the new one. |
| `lw_revert_scene(confirm=)` | Reload the scene from disk, discarding changes; needs `confirm=True`. |
| `lw_export_object(item, filename, format=, overwrite=)` | Export one object as LWO copy, LWO2, transformed LWO, OBJ or transformed OBJ; checks the file appeared. |
| `lw_set_obj_export_scale(scale)` | Set the scale applied to OBJ exports. |
| `lw_toggle_obj_export_option(option)` | Flip one OBJ export option (write normals, merge points, ...). |
| `lw_get_scene_file_items(filename)` | List the objects, lights and cameras in a scene file without opening it, and any files LightWave would not find. |
| `lw_load_from_scene(filename, items=, kinds=, attended=, timeout_seconds=)` | Add items from another scene to the open one, with motion, bones and settings. Pick by name, id or kind, or take everything. Items bring their children and parents. The open scene's settings and the Content Directory stay as they are. Older scene formats and missing files make Layout ask a question, so those need `attended=true` and someone to click No. |
| `lw_load_audio(filename)` | Put a WAV file on the timeline, starting at time 0. It is saved with the scene. |
| `lw_get_audio(levels=, max_frames=)` | The sound's file and length, the frames where sounds start (`beats`, for putting keys on), and optionally how loud every frame is. |
| `lw_clear_audio()` | Take the sound off the timeline. |
| `lw_load_scene(filename, change_content_directory=, attended=)` | Load a scene file, replacing the current scene. Missing files are listed first and nothing is loaded; it waits until every item is there. The Content Directory only changes when asked. A scene whose files are relative to a project folder has to be in a `Scenes` folder there, because LightWave picks that folder itself |
| `lw_list_surfaces()` | List the surfaces of every object in the scene, by object file. |
| `lw_clear_scene()` | Clear the scene back to its default empty state. |
| `lw_set_content_directory(path)` | Set LightWave's base Content Directory. |
| `lw_get_motion_options(item)` | Read an item's per-channel motion options: controller per channel, controller multiplier/offset, limits (which channels, min/max), axis locks, pivot, align-to-path look-ahead and look steps. Rotation in degrees. |
| `lw_set_channel_limits(item, channel, minimum=, maximum=, enabled=)` | Set or switch off the limit on one channel (X Y Z H P B SX SY SZ; rotation in degrees). Switches the limit on first, because the native range command is ignored while it is off. |
| `lw_set_channel_controller(item, channel, controller)` | Choose the controller of one channel: keyframes, targeting, align_to_velocity, ik, align_to_path, pole, same_as_item, or spline (X, Y, Z only). Anything else is refused: the native command stores invalid codes. |
| `lw_set_channel_stiffness(item, channel, stiffness)` | Joint stiffness of one channel; refused unless its controller is IK. Can't be read back. |
| `lw_set_pivot(item, position=, rotation=)` | Set the pivot point ([x,y,z]) and pivot rotation ([h,p,b] degrees). |
| `lw_set_path_alignment(item, look_ahead=, max_look_steps=, reliable_distance=)` | How an item turns to follow its path. Needs a channel on align_to_path or align_to_velocity. |
| `lw_set_spline(item, spline=, fit=)` | Choose the curve object an item travels along (`none` removes it) and the fit mode. Put X, Y and Z on the spline controller too. |
| `lw_set_spline_shape(curve, closed=, sideways=)` | Close a curve used as a spline, or flip it sideways. |
| `lw_set_same_as_item(item, transform, source=, blend=, method=, world=)` | Make an item copy another's position, rotation or scale, with a blend amount. Put the channels on the same_as_item controller too. |
| `lw_get_plugin_settings(plugin_class, index, item=)` | Read a plug-in's saved settings: the raw block from a temporary scene copy (the format is each plug-in's own, with no field names). Needs LightWave on this machine. |
| `lw_set_plugin_settings(plugin_class, index, lines, item=)` | Change a plug-in's saved settings: edits its block in a scene copy and reloads the scene. Side effects: the scene's filename becomes a temporary copy (save with `lw_save_scene_as`). Same line count as the read; read back and checked. For a scene that uses files from inside the Content Directory the copy is written there and deleted after the load. |
| `lw_get_instancers(item=)` | The instancers in the scene or on one object: kind, where the copies go and which objects are copied. |
| `lw_add_instancer(item, kind, sources, settings=, hide_sources=)` | Fill the scene with copies of objects: a `grid`, `ring`, scattered over a `surface`, on `points` or `polygons`, or along a `path`, e.g. `("hill", "surface", [{"item": "tree", "scale": [0.8, 1.3]}], {"count": 500})`. Reloads the scene like `lw_set_plugin_settings`. |
| `lw_set_instancer(item, index, settings=, sources=)` | Change an instancer; what you leave out stays. |
| `lw_remove_instancer(item, index)` | Remove an instancer and its copies. |
| `lw_set_dynamics_body(item, kind)` | Put an item into the Bullet simulation (rigid, static, kinematic, parts, deforming, a force field or a constraint), or `none` to take it out. |
| `lw_get_dynamics(item=)` | The world's settings and which items take part; with `item`, all of its settings. |
| `lw_set_dynamics(item, settings)` | Change a body's, field's or constraint's settings, e.g. `{"mass": 5, "bounciness": 0.8}`. Angles in radians. |
| `lw_set_dynamics_world(gravity=, steps_per_second=, time_scale=, start_time=, enabled=)` | Change the Bullet world. |
| `lw_bake_dynamics(items=, end=, step=, keep=)` | Turn rigid bodies' simulated motion into keyframes. Up to two seconds per frame read. |
| `lw_set_constraint_bodies(item, body1=, body2=)` | Choose the bodies a constraint joins. Reloads the scene from an edited copy (written into the Content Directory, then deleted, when the scene uses files from there). |
| `lw_reset_dynamics()` | Recalculate the simulation if the motion shown looks out of date. |
| `lw_calculate_fx(timeout_seconds=)` | Run the cloth, soft, hard and particle FX over the frame range, and wait for it. Windows, on the LightWave machine. |
| `lw_get_particles(item, frame=, limit=)` | Where an emitter's particles are: how many are alive, their bounds and centre in the scene, and some positions. Calculate first. |
| `lw_get_fx_settings(item)` | The FX plug-ins on an item, with named settings for cloth, soft and hard bodies, particles, collision, wind and gravity. |
| `lw_set_fx_settings(item, kind, settings)` | Change those settings, e.g. `("flag", "cloth", {"fix": "pin"})`. Reloads the scene like `lw_set_plugin_settings`. Keep a collision's `bounce_percent` at 100 or more (it starts at 200): below that cloth sinks into the object. |
| `lw_get_images()` | List the Image Editor's images: name, filename, size, alpha, frames. |
| `lw_get_compositing()` | Read the Compositing panel: background, foreground and alpha images, plus key, fader alpha, dissolve, clip colors and background sync frame (read from a temporary scene copy). |
| `lw_load_image(filename)` | Add an image to the Image Editor (LoadClip); an image already in the list is not loaded twice. |
| `lw_set_compositing_image(slot, image)` | Choose the background, foreground or foreground alpha image by Image Editor name, or `none` to clear the slot. |
| `lw_set_foreground_options(key=, fader_alpha=, dissolve=, low_clip_color=, high_clip_color=)` | Foreground key, clip colors (0-1 rgb), dissolve (0-1) and fader alpha; read back. |
| `lw_sync_background_image(frame)` | Frame at which the background sequence starts (SyncImageToFrame). |
| `lw_remove_image(name)` | Remove an image from the Image Editor (done by the ring). |
| `lw_get_item_plugins(item=)` | Read the plug-ins applied to an item (displacement, motion, custom object, object replacement) with their 1-based indexes and disabled flags; with no item, the scene-wide ones (image/pixel filters, volumetrics, environments, masters, generics). |
| `lw_list_plugins(plugin_class)` | List every plug-in registered under a class, with its file path. |
| `lw_apply_plugin(plugin_class, name, item=)` | Apply a plug-in with default settings; reports the new index. `FX_HardLink` (rigid pieces carried by a cloth chain) reloads the scene. |
| `lw_remove_plugin(plugin_class, index, item=)` | Remove the plug-in at an index. |
| `lw_set_plugin_enabled(plugin_class, index, enabled, item=)` | Enable or disable a plug-in; reads the flag back. |
| `lw_reorder_plugin(item, plugin_class, position, index= or name=)` | Move an item's plug-in to a position in its list. |
| `lw_set_plugin_description(item, plugin_class, index, description)` | Set the note shown beside a plug-in. |
| `lw_activate_master(name)` / `lw_remove_master(name)` | Add or remove a Master plug-in in Master Plugins (never the connector's own). |
| `lw_add_plugins(filename)` | Register a plug-in file with the running Layout; reports the new plug-in names. |
| `lw_flush_unused_plugins()` | Unload plug-in modules that are not in use. |
| `lw_get_render_globals()` | Read the global render settings: the render-options flags (raytrace transparency/occlusion, Z-buffer AA, limit dynamic range...), light samples, ray cutoff, dynamic range, Z min/max, pixel-filter multithreading, caustics/radiosity values, lens flare values and the backdrop gradient colours and squeeze. |
| `lw_set_global_render_settings(ray_cutoff=, light_samples=, z_min=, z_max=, dynamic_range_min=, dynamic_range_max=, sky_squeeze=, ground_squeeze=)` | Set those values; reports the read-back. |
| `lw_set_render_flag(flag, enabled)` | Switch raytrace transparency/occlusion, limit dynamic range, use Z min/max, depth buffer AA or multithreaded pixel filters to a known state. |
| `lw_get_camera_properties(name)` | Read a camera's zoom, focal length/distance, f-stop, blur length, flags (stereo, limited region, depth of field, particle blur...), resolution, pixel aspect, film size, region, motion blur, antialiasing, diaphragm, stereo and shutter values. |
| `lw_set_camera_properties(camera, ...)` | Set focal distance, diaphragm, pixel aspect, film height, blur length, blur passes, antialiasing, oversampling, field rendering, stereo values, resolution preset/multiplier, overscan and limited-region position; refuses a value whose precondition is off, and reports the read-back. |
| `lw_set_camera_flag(camera, flag, enabled)` | Switch depth of field, particle blur, motion blur, stereo, use-convergence-point or limited region to a known state. |
| `lw_get_light_properties(name)` | Read a light's shadow type and colour, flags (no diffuse/specular, lens flare, volumetric, visible to camera, cast shadows...), quality, intensity, range, cone angles, nodes and volumetric values. |
| `lw_set_light_properties(light, shadow_type=, shadow_color=, edge_angle=)` | Set shadow type (off/raytrace), shadow colour and a spotlight's edge angle (degrees); reports the read-back. |
| `lw_set_light_flag(light, flag, enabled)` | Switch a light toggle (affect diffuse/specular/OpenGL, volumetric, visible to camera, cast shadows, lens flare, use nodes) to a known state. |
| `lw_get_object_properties(name)` | Read an object's Object Properties: shadows, dissolve, fog level, flags (matte, unseen by camera/rays/radiosity...), bump, edges, matte/edge colour, thicknesses, patch and metaball levels. |
| `lw_set_object_properties(item, dissolve=, fog_level=, shadow_offset=, bump_distance=, ...)` | Set the confirmed numeric Object Properties; checks preconditions first and reports the value read back. |
| `lw_set_object_flag(item, flag, enabled)` | Switch an object toggle (matte, distance dissolve, bump, shadows, shrink edges, unseen by camera/rays/radiosity, unaffected by fog) to a known state. |
| `lw_get_scene_timing()` | Read frame rate, frame range, Step field and the playhead (frame and seconds). |
| `lw_go_to_frame(target)` | Move the playhead: a frame number, or first/last/next/previous/next_key/previous_key. |
| `lw_set_scene_timing(fps=, first_frame=, last_frame=, frame_step=)` | Set the frame rate, range and Step; reads the timing back. |
| `lw_delete_key(item, frame)` | Delete the keys at one frame of an item (converts frames to the seconds DeleteKey wants). |
| `lw_offset_item(item, position=, rotation=, scale=)` | Move/turn/scale an item BY an amount from where it is now and key it at the playhead. |
| `lw_save_motion(item, filename)` | Save an item's keys to a .mot file. |
| `lw_load_motion(item, filename)` | Load a .mot file onto an item, replacing its keys. |
| `lw_get_curves(item, channel=)` | Read each channel's keys with their curve shape and settings, and the behaviour before the first and after the last key. |
| `lw_set_curve(item, channels, shape=, frames=, ...)` | Change how existing keys curve (tcb, linear, stepped, hermite, bezier_2d) and the pre/post behaviours, then read them back. |
| `lw_add_envelope(item, channel)` | Give a light, camera or object setting an envelope so it can be animated (names: see `PLAN.md` "Envelope channel names"). |
| `lw_remove_envelope(item, channel)` | Remove that envelope and its keys; the setting keeps the current frame's value. |
| `lw_set_envelope_key(item, channel, frame, value, shape=)` | Add or change a key on an enveloped setting; a colour takes [r, g, b]. |
| `lw_delete_envelope_key(item, channel, frame)` | Delete the key at a frame on an enveloped setting. |
| `lw_get_item_state(item=)` | Read active, locked, visibility, wireframe color, icon scale and the Scene Editor expand flags of one item or all. |
| `lw_set_item_state(item, active=, locked=, visibility=, color=, ...)` | Change those settings and read them back. |
| `lw_set_auto_key(enabled)` | Turn Auto Key on/off; while on, setting a transform makes a key. |
| `lw_undo(steps=1)` | Undo in Layout (1-50 steps). Undoes moves and keyframes only; property, surface, node, parent, rename, bone and compositing edits and item adds/deletes are skipped. With nothing left it removes the connector's ring, which the result reports (`ring_alive`). |
| `lw_redo(steps=1)` | Redo after an undo. Reports `ring_alive` too. |
| `lw_select(mode, name=)` | Change the selection (by name, parent/child/siblings, first/last/next/previous, all objects/lights/cameras/bones) and report it. |
| `lw_delete_item(item, auto_confirm=)` | DELETE an object, light, camera or bone; deleting an object also deletes its children. Reports everything removed. |
| `lw_clear_items(kind, object=, auto_confirm=)` | DELETE all objects, lights, cameras, or one object's bones. Always keeps one light and one camera. |
| `lw_add_item(kind, name=)` | Create a null, camera or light (distant/point/spot/linear/area); reports the names that appeared. |
| `lw_clone_item(item, count=)` | Clone an object; reports the new names. |
| `lw_mirror_item(item, axis="x", flip=, children=)` | Make a mirrored copy of an object, light or camera, with its keys, curves and everything parented below it. |
| `lw_replace_item(item, filename=, layer=, null_name=)` | Swap an object for another file (or one layer of it) or a null; keys, parent, children and ID stay. Unsaved surface changes of the old object are lost unless another item uses its file. |
| `lw_rename_layer(item, name, layer=)` | Rename a layer of a multi-layer object (one word). Save the object to keep the name. |
| `lw_rename_item(item, new_name)` | Rename an object, light, camera or bone (bones by numeric ID). |
| `lw_set_light_type(light, light_type)` | Change a light between distant, point, spot, linear and area. |
| `lw_get_lens_flare(light)` | Read a light's lens flare settings (switches, intensity, ring, streaks...) and the scene-wide elements and element shape, from a saved scene copy. |
| `lw_set_light_projection(light, image, size=, repeat=)` | Make a light project a picture (slide projector, gobo). `size` 1 fills a spot light's cone; for other lights it is metres. |
| `lw_remove_light_projection(light)` | Take the projected picture off again. |
| `lw_set_lens_flare(light, switches=, intensity=, ...)` | Set a light's flare options and confirm them. Ring, random-streak, nominal-distance and distortion values need their switch on. |
| `lw_set_lens_flare_element(element, element_type=, position=, size=, color=)` | Set one of the 16 reflection elements. Scene-wide: all lights share them. |
| `lw_set_global_lens_flares(enabled=, intensity=, element_shape=)` | Scene-wide flare on/off, intensity and polygon element shape. |
| `lw_get_preferences()` | Read six Layout preferences (legacy-scene protection, multithreaded mesh evaluation, image cache on/size, autosave objects/scene) from a saved config. |
| `lw_set_preference(name, value)` | Set one of those and confirm it from the config. `image_cache_max` needs the cache on. Preferences stay changed for the session: put a value back after a test. |
| `lw_save_config(filename)` | Save a copy of Layout's configuration (the main file plus `.keys.cfg` and `.menus.cfg` beside it). Never over an existing file. |
| `lw_get_preview_range()` | Read the Make Preview frame range (first, last, step) from a saved scene copy. |
| `lw_set_preview_range(first_frame=, last_frame=, frame_step=)` | Set the Make Preview range and confirm it from a saved scene copy. Preview itself (MakePreview, PlayPreview...) is not wrapped: it needs human clicks. |
| `lw_set_dialog_handling(alert_level=, auto_confirm=)` | Stop some dialogs blocking Layout: `alert_level` high/medium/low, `auto_confirm` answers confirmation questions for you (Yes). |
| `lw_get_content_directories()` | Read every Preferences > Paths folder (and Content, Temp, Plugins...), by LightWave's internal names. |
| `lw_set_content_type_directory(content_type, dirname)` | Set one Paths folder ("Objects", "Scenes", "Vertex Cache", ...); reads it back. Refuses the four LightWave ignores. |

**A cape on a character**, tried on a body bent by its bones: pin the cape's top edge with a
point set; `lw_set_parent` the cape to the *bone* it hangs from (use the bone's id; with Layout's Parent in Place on, it stays where it is);
give the cape `FX_MotionDrive` with `fix` the point set, a `gravity` and `collision_detect` "all"; give
the body `FX_Collision` with `type` "object", or "object_subdiv" if it is subdivided. Straps
(`FX_MetaLink`) and plates (`FX_HardLink`) are parented to the cape. Then `lw_calculate_fx`.
For a detailed character, put `FX_Collision` on a simple closed copy of the body that uses the same bones.
Settings that worked on a 1.9 m character: `spring` 20000 with `viscosity` 10 (without the damping it
overstretched), `sub_structure` 500, `collision_offset` 0.02. Keep the pinned edge narrower than the
shoulder joints: its corners follow the chest, so a moving shoulder goes into them.
If a fast movement overstretches the cloth, try a `resolution` of 0.005 or 0.0025. Leave it at 0.01 otherwise:
the finer values stretched the same cape more at normal speed.
Long stiff hair over a cape: model it clear of the cape, and put `FX_Collision` on a simple closed slab
along its inner side, on the head bone, rather than on the strands.
Soft hair: guide each strand with a chain of 2-point polygons parented to the head bone, with its first
points fixed and outside the scalp. Put `FX_MotionDrive` on the chains (spring 60000, viscosity 10,
sub_structure 500, gravity -4, `collision_detect` "all", collision_offset as thick as a strand) and
`FX_MetaLink` on the strands, parented to the chains; give the cape `FX_Collision` of type object as well.
Ribbons of polygons do not work as guides: they collide with themselves and are flung about.
Hair that is styled to stand out falls with those settings. Add `hold_structure` 500 (5000 is stiffer), which
pulls it back to its modelled shape, with sub_structure 5000, viscosity 40 and a collision_offset smaller than
the gaps between the strands (0.01), or they push each other into kinks.

**A character from an FBX file**: load it as a scene (Layout's "FBX Import", or `LoadScene`), not as an
object, which brings the mesh without its bones. LightWave asks about the Content Directory (No keeps it)
and then shows the importer's window: "Import Joints as" LightWave Bones. Someone has to click both.

**Item queries & hierarchy**

| Tool | Description |
| --- | --- |
| `lw_get_item_id(name)` | Resolve an item's name to its ID (8 digits, hexadecimal: `1000001a`), or an ID to its name. Every tool takes either; `lw_get_hierarchy` lists all IDs. When an object and a light share a name, light tools find the light, but tools for any item take the object, so give those the ID. |
| `lw_get_transform(name)` | Get the position/rotation (degrees)/scale of an item or a bone (name or id) at the live playhead, and its position in the scene. |
| `lw_get_hierarchy()` | Get every item's parent, IK target/goal/pole, and bone chains. |
| `lw_get_channels(name)` | Get the full keyframe/envelope structure of an item or a bone (name or id). |
| `lw_get_current_time()` | Get the live playhead's frame and time (seconds). |
| `lw_probe_channels(name)` | Diagnostic: raw channel-group introspection. |

**Selection**

| Tool | Description |
| --- | --- |
| `lw_get_selection()` | Get every item's name/type and current selected state. |
| `lw_add_to_selection(item)` | Add an item to the current multi-selection. |
| `lw_remove_from_selection(item)` | Remove an item from the current multi-selection. |

**Hierarchy & IK**

| Tool | Description |
| --- | --- |
| `lw_set_parent(child, parent)` | Reparent one item to another. |
| `lw_set_target(item, target)` | Set an item's target and aim it there (H and P go to the targeting controller). |
| `lw_set_goal(item, goal)` | Set an item's IK goal. |
| `lw_set_pole(item, pole)` | Set an item's IK pole. |
| `lw_set_ik_options(item, goal_strength=, ik_fk_blending=)` | Set chain-level IK numeric properties. |
| `lw_toggle_ik_flag(item, flag)` | Flip "Full-time IK" or "Unaffected by IK". |

**Cameras**

| Tool | Description |
| --- | --- |
| `lw_get_camera_info(name=)` | Get resolution, focal length, f-stop, field of view (degrees), and shutter properties. |
| `lw_set_camera(camera, zoom_factor=, f_stop=, aperture_height=, shutter_open=, shutter_efficiency=, rolling_shutter=)` | Set a camera's zoom, DOF, and motion-blur shutter properties. |
| `lw_set_camera_resolution(width, height)` | Set the scene's render resolution. |

**Lights**

| Tool | Description |
| --- | --- |
| `lw_get_light_info(name=)` | Get a light's type, falloff, color, intensity, and range. |
| `lw_set_light(light, intensity=, color=, falloff_type=, cone_angle=, volumetric_samples=, volumetric_intensity=)` | Set a light's intensity, color, falloff, cone angle, and volumetrics. |
| `lw_include_light(light, obj)` / `lw_exclude_light(light, obj)` | Manage a light's object inclusion/exclusion list. |
| `lw_include_object_light(obj, light)` / `lw_exclude_object_light(obj, light)` | Same relationship, set from the object's own side. |

**Surfaces & node graphs**

| Tool | Description |
| --- | --- |
| `lw_get_surface_info(name)` | Get a surface's color/diffuse/luminosity/specularity/glossiness/etc. |
| `lw_set_surface(surface, color=, diffuse=, luminosity=, specularity=, glossiness=, reflection=, transparency=, smoothing=)` | Set a surface's basic properties, through its shader node; `smoothing` is an angle in degrees (0 gives facets). A Principled BSDF has only color, luminosity, specularity and transparency. |
| `lw_get_surface_nodes(surface=)` | List every node in a surface's node graph. |
| `lw_get_node_inputs(surface=, node=)` | List a specific node's real parameter names. |
| `lw_get_node_channel(surface=, node=, channel=)` | Read a node parameter's actual keyframe data. |
| `lw_set_node_key(node, channel, frame, value, surface=)` | On an animated node input, change the key at `frame` or add one there (value in the same units as `lw_get_node_values`). |
| `lw_delete_node_key(node, channel, frame, surface=)` | Delete the key at `frame` on an animated node input (won't delete the last key). |
| `lw_set_node_envelope(node, input_name, keys=, surface=, pre_behavior=, post_behavior=)` | Animate a surface node input: add its envelope and set all its keys (`[{"frame", "value", "shape"}]`; `[r, g, b]` for a colour). Save the object to keep it. |
| `lw_remove_node_envelope(node, input_name, surface=, value=)` | Stop animating a node input, leaving it at `value` or its first key. |
| `lw_get_node_values(node, surface=)` | Read every stored input value of a node (e.g. Principled's Color, Roughness), with its units; animated inputs are marked `enveloped` and include their keys. Simple nodes (Color, Scalar, Image, Gradient, textures) also give settings, names, the picture and gradient keys. Color, Scalar and Bump Layer nodes give their texture `layers`. |
| `lw_set_texture_layer(node, layer, settings, surface=)` | Change one layer of a Color, Scalar or Bump Layer node: on, blend, opacity, picture, projection, wrapping, pattern and its settings, place, gradient keys. Named as `lw_get_node_values` shows them. |
| `lw_add_texture_layer(node, type, settings=, at=, surface=)` | Add an image, procedural or gradient layer, on top or at a place in the order. |
| `lw_remove_texture_layer(node, layer, surface=)` | Remove a layer. |
| `lw_find_texture_maps(folder, naming=)` | Which texture maps a folder has, by how the file names end: one set for each material, with its tiles. |
| `lw_set_texture_maps(surface, maps, material=, uv=, shader=, opacity=, normal_green=, displace=, displace_zero=, replace=)` | Build a surface's material from a folder of texture maps (color, ao, roughness, metallic, normal, height, opacity, emissive or a packed orm), e.g. `("ARM", "D:/tex/arm")`. Says what each map feeds, what was left out and why. `displace=0.05` makes a height map really move the surface, by that many metres from black to white; the surface needs many polygons or subpatches. |
| `lw_set_node_input(node, input_name, value, surface=)` | Set one input value - one number, or three 0-1 numbers for a color. Percent is a fraction (35% = `0.35`). Refuses animated (enveloped) inputs. On simple nodes also a setting, a name, a picture's path (`Image`, also on a NormalMap; `rock.<UDIM>.png` is a tile set) or a gradient's `Keys` (`[{"position", "color", "alpha", "shape"}]`, shape spline, linear or stepped). |
| `lw_add_node(surface=, node_type=, x=, y=, unlisted=)` | Create a new node (added disconnected; at the graph's origin unless `x`/`y` are given). A type that is neither known nor in the graph is refused, because LightWave hangs on a wrong one; the refusal lists the known types. `unlisted=True` skips that check, for a plug-in's node whose exact `server_user_name` you have read. |
| `lw_connect_nodes(surface=, from_node=, to_node=, input_name=, output_name=)` | Wire one node's output into another's input, replacing what fed it (`to_node="Surface"` is the root, e.g. its `Material` input). Reports the connections LightWave actually has afterwards. |
| `lw_disconnect_nodes(surface=, to_node=, input_name=)` | Remove the wire feeding one input. |
| `lw_remove_node(node, surface=)` | Delete a node and every wire to or from it ("Surface" and "Input" are refused). |
| `lw_move_node(node, x, y, surface=)` | Reposition a node in the Node Editor (cosmetic). Axes run backwards - larger x goes left, larger y goes up - at roughly a pixel per unit; for spacing nodes apart, not exact placement. |
| `lw_probe_surf()` | Diagnostic: list `SURF_*` constants from the SDK. |

**Bones & rigging**

| Tool | Description |
| --- | --- |
| `lw_set_bone(item, strength=, rest_length=, rest_position=, rest_rotation=, weight_map_name=, falloff_type=, min_range=, max_range=, bone_type=)` | Set a bone's rigging properties; `bone_type` is "z_axis" or "joint". |
| `lw_toggle_bone_flag(item, flag)` | Flip a bone's toggle flag (`active`, `limited_range`, `weight_map_only`, `strength_multiply`, `joint_comp`, `joint_comp_parent`, `muscle_flex`, `muscle_flex_parent`, `bulge`, `bulge_parent`, `twist`). |
| `lw_set_bone_deform(item, joint_comp=, joint_comp_parent=, muscle_flex=, muscle_flex_parent=, bulge=, bulge_parent=, twist=)` | Set the muscle/joint-compensation family's amount fields. |
| `lw_get_bones(item, include_scene_settings=)` | Read every bone of an object from LWBoneInfo: type, strength, rest values, limits, falloff, amounts, weight map and the nine readable switches; optionally the bone source and each bone's joint-style drawing. |
| `lw_add_bone(item, name, parent_bone=, joint=)` | Add a bone (AddBone/AddChildBone) or joint-type bone (AddJoint/AddChildJoint) to an object; returns the new bone with its id. |
| `lw_set_bone_flag(item, flag, enabled)` | Turn a bone switch on or off by reading first and checking after (the readable switches of `lw_toggle_bone_flag`). |
| `lw_set_limited_bones(item, number)` | Set the object's Limited Bones number (NumLimitedBones). |
| `lw_set_bone_source(item, source)` | Make an object use another object's bones (BoneSource), or `none`. |
| `lw_set_bone_draw_as_joint(item, enabled)` | Draw a bone in the joint style (BoneMayaStyleDraw), by bone id. |
| `lw_set_morph(item, target=, amount=)` | Set an object-to-object Morph target/amount, and switch the object's morph step on if it is off. To animate it: `lw_add_envelope(item, "MorphAmount")`, then `lw_set_envelope_key`. |
| `lw_save_endomorph(item, name)` | Bake an object's current deformed positions into a new Endomorph vmap. |
| `lw_toggle_use_morphed_positions()` | Flip "Use Morphed Positions". |

**Object visibility**

| Tool | Description |
| --- | --- |
| `lw_toggle_object_visibility(item, flag)` | Flip a render-visibility flag (`unseen_by_rays`, `unseen_by_camera`, `unseen_by_radiosity`, `unaffected_by_fog`). |
| `lw_set_alpha_channel_mode(item, mode)` | Set an object's Alpha Channel dropdown mode. |

**Render & render globals**

| Tool | Description |
| --- | --- |
| `lw_render_frame(frame=)` | Render a single frame in Layout. Its Render Status window then waits for a click on Continue. |
| `lw_render_selected(objects, frame=)` | Render only the named objects in Layout, on screen. No file, no picture back, and the same waiting window. To look at objects without that, use `lw_snapshot(only=[...])`. |
| `lw_render_scene(auto_frame_advance=)` | Render the full configured frame range. Pass `auto_frame_advance=True` first: with it off, the render stops after frame 0 waiting for a click. |
| `lw_snapshot(frame=, camera=, width=, timeout_seconds=, only=, quick=)` | `only=["name", ...]` draws just those objects. See the scene: render one frame and get the picture back. Uses the command line renderer on a copy of the scene and its objects, so unsaved changes show and your settings and files are left alone. Calculated cloth, soft and hard FX show in the shape Layout has them in, particles as plain balls, and items linked to them (FX_Link) where they are. `quick=True` leaves out radiosity and most samples, for places and framing in a heavy scene; the picture is darker and rougher. |
| `lw_catalog_objects(folder, catalog, pictures=, older_versions=, seconds=)` | Catalog every object file in a folder without touching the open scene: size, named parts, surfaces, maps, missing images, which way it faces, older versions, color variants of one shape, and a picture of four sides. Kept in a folder of your choice, with an `index.html` to browse. Calling it again does only what changed or was left over. |
| `lw_find_in_catalog(catalog, words=, object=, older_versions=, limit=)` | Search a catalog by file, part, surface, image or note, or get everything about one object with its picture. |
| `lw_note_in_catalog(catalog, object, title=, note=, tags=, faces=)` | Write down what a file can't tell: what a model is, which version to use, which way it faces. Kept when the catalog is made again. |
| `lw_compare_image(image, render=, frame=, camera=, size=, only=, quick=, timeout_seconds=, save_as=, overwrite=)` | Compare a photo, painting or earlier render with the scene, to rebuild it in Layout: the two side by side, blended over each other and as outlines (the picture's orange, the scene's blue, white where they meet), with numbers for brightness, color and how well the outlines meet. The scene is rendered in the picture's shape. `render=` compares with a picture file instead of the scene; `save_as=` keeps the sheet as a `.png`. |
| `lw_preview_animation(filename, first=, last=, step=, camera=, width=, timeout_seconds=, overwrite=, only=, sound=, quick=)` | See the animation: render a range of frames into one `.html` page that plays them at the scene's speed, with pause and a frame slider, and get up to five of the frames back. If the scene has a sound, its part for these frames is in the page too, behind a "Sound on" button (`sound=False` leaves it out). |
| `lw_create_object(filename, kind=, size=, sides=, color=, points=, polygons=)` | Make a box, plane, sphere, cylinder, cone or custom mesh, save it as an object file and load it. |
| `lw_get_bounds(items=)` | Each object's size and position in the world (bounding box) at the current frame, and which boxes overlap. |
| `lw_locate_in_view(items, camera=, frame=)` | Where items are in a camera's picture, without rendering: their edges as parts of the picture and how far ahead they are. |
| `lw_place_in_view(item, x, y, distance= or ground= or on=, tilt=, anchor=, camera=, frame=)` | Put an item at a spot of the picture, e.g. `("Robot", 0.3, 0.8, ground=0)`: a third from the left, standing on the grid. `distance` is metres ahead of the camera; `on="Terrain"` stands it on the surface seen at that spot. |
| `lw_stand_on(item, on, x=, z=, below=, tilt=)` | Set an item down on other objects (terrain, stairs, a table) until it just touches, where it is or at a place in the world. `tilt=True` lets it lean with the ground, as a crate, a rock or a car would. |
| `lw_follow_ground(item, on, frames, tilt=, step=, height=, below=)` | Make an item that already moves follow the ground from one frame to another, e.g. `("Car", "Terrain", [0, 120], tilt=True)`. Sets its height every `step` frames, and with `tilt` how it leans; its way and heading stay. |
| `lw_fit_camera(items, camera=, frames=, margin=)` | Move the camera, still looking the same way, until the items just fill its picture, also over a range such as `frames=[0, 60]`. |
| `lw_get_render_outputs()` | Read Render Properties > Output: every buffer's save flag, output path, filename, file format and colour space. |
| `lw_set_render_output(buffer=, output_path=, filename=, file_format=, save=, use_preferences_output=)` | Set where a buffer's render is saved. `lw_render_scene` then writes the files; `lw_render_frame` never saves. |
| `lw_get_scene_output()` | Read the scene's Multi-Layer output settings and the unpremultiply-alpha flag. |
| `lw_save_render_settings(filename, what=, overwrite=)` | Save render settings to a file, to use again or in another scene. `what`: `render_and_gi` (default), `render`, `global_illumination`, or `buffers` (every render buffer's switches, folder, file name and format). Frame range, Ray Cutoff, backdrop and the camera's own settings are not included. |
| `lw_load_render_settings(filename=, preset=)` | Put them back, from such a file or a named LightWave preset, and check the result. |
| `lw_save_render_preset(name, what=, comment=)` | Add the settings to LightWave's own Render Preset menu. |
| `lw_get_render_presets()` | List those presets. |
| `lw_set_scene_output(multilayer_enabled=, use_output_path=, multilayer_path=, multilayer_filename=, unpremultiply_alpha=)` | Set them and confirm from a saved copy of the scene. With Multi-Layer on, `lw_render_scene` writes one `.exr` per frame. |
| `lw_add_custom_buffer(name)` | Add a custom render buffer. |
| `lw_remove_custom_buffer(name)` | Remove a custom render buffer (built-in ones stay). |
| `lw_abort_render()` | Abort an in-progress render. |
| `lw_get_render_status()` | Get real render completion state and progress, not a time-based guess. |
| `lw_set_render_globals(threads=, tile_size=)` | Set render thread count / tile size. |
| `lw_get_color_space()` | Read every colour space setting (display, final render, file types, alpha, ...), the four CS checkboxes, and the colour spaces available. |
| `lw_set_color_space(display=, final_render=, buffer=, embedded_alpha=, picked_colors=, light_color=, palette_files=, eight_bit_files=, float_files=, alpha=, auto_sense=, correct_opengl=, affect_picker=, convert_8bit_to_float=)` | Set colour spaces by name (e.g. `final_render="sRGB"`); unknown names are refused before anything is sent. |
| `lw_get_render_options()` | Read the Render tab: raytrace shadows/reflection/refraction, recursion limits, diffuse bounces, reflection/refraction/SSS samples. |
| `lw_set_render_options(raytrace_shadows=, raytrace_reflection=, raytrace_refraction=, ray_recursion_limit=, ..._recursion_limit=, diffuse_bounces=, ..._samples=, ray_precision=, polygon_intersection=, noise_filter=, despike=, despike_tolerance=)` | Set the Render tab's quality settings; reads back what LightWave exposes. |
| `lw_get_antialiasing(camera=)` | Read a camera's antialiasing: min/max samples, adaptive sampling and threshold, filter radius, and the reconstruction filter. |
| `lw_set_antialiasing(camera=, min_samples=, max_samples=, adaptive_sampling=, adaptive_threshold=, filter_radius=)` | Set a camera's antialiasing (draft vs. final quality); reads every value back to confirm. |
| `lw_toggle_global_illumination()` | Flip "Enable GI". |
| `lw_set_gi_interpolated(enabled)` | Set GI's "Interpolated" mode. |
| `lw_get_object_gi(item)` | Read an object's own GI settings (mode, rays, pixel spacing, angular tolerance) and whether Enable GI is on. |
| `lw_set_object_gi(item, mode=, angular_tolerance=, brute_force_rays=, primary_rays=, secondary_rays=, min_pixel_spacing=, max_pixel_spacing=)` | Set an object's own GI settings (Object Properties > Global Illum); checks the preconditions first. |

**Scene environment**

| Tool | Description |
| --- | --- |
| `lw_set_backdrop(color=, zenith_color=, sky_color=, ground_color=, nadir_color=)` | Set the flat backdrop color and the four gradient-backdrop stops; warns when the colour set is not the kind being drawn. |
| `lw_toggle_gradient_backdrop()` | Flip "Gradient Backdrop". |
| `lw_toggle_volumetrics()` | Flip the scene's "Enable Volumetrics" (Fog panel gate). |
| `lw_toggle_volumetric_lights()` | Flip the scene-wide "Enable Volumetric Lights". |
| `lw_get_fog()` | Read the scene fog: type, distance range, amount range, and color. |
| `lw_set_fog(type=, min_distance=, max_distance=, min_amount=, max_amount=, color=, use_backdrop_color=)` | Set the fog, or animate it by giving a list of keys for a distance, an amount or the color. Reloads the scene from an edited copy. |
| `lw_set_scene_values(radiosity_intensity=, dynamic_range_min=, dynamic_range_max=, foreground_dissolve=, caustics=)` | Set or animate the radiosity intensity, the dynamic range limits and the foreground image's dissolve; switch caustics on or off. Reloads the scene like `lw_set_fog`. |
| `lw_get_scene_values()` | Read fog, radiosity intensity, caustics, dynamic range limits and foreground dissolve with their keys, and whether the switches they need are on. |

**Animation**

| Tool | Description |
| --- | --- |
| `lw_set_keyframe(name, frame, position=, rotation=, scale=)` | Create a keyframe for an item at a given frame. Warns when IK, a target or another controller drives the channel, so the key has no effect. |

See "Detailed Tool Notes" below for what each tool's confirmed-live
behavior, real preconditions, and open caveats actually are - the
table above is a quick reference, not the full story.

## Example Workflow

A typical Claude conversation might do this, one tool call per step:

```
lw_create_null(name="Anchor")
lw_set_keyframe(name="Anchor", frame=0, position=[0, 0, 0])
lw_set_keyframe(name="Anchor", frame=30, position=[0, 5, 0])

lw_load_object(filename="C:/scenes/props/crate.lwo")
lw_set_surface(surface="Crate", color=[0.6, 0.4, 0.2], diffuse=0.8)

lw_set_camera_resolution(width=1920, height=1080)
lw_render_frame(frame=15)
lw_get_render_status()
```

You don't write this yourself - you'd just ask Claude in plain English
("create a Null that moves up over a second, load this crate object, give
it a brown surface, and render frame 15"), and Claude calls the underlying
tools shown above.

## Protocol Details

- **Claude ↔ MCP server**: stdio (standard input/output), the standard
  local MCP transport - Claude Desktop launches `server.py` as a
  subprocess.
- **MCP server ↔ LightWave (writes)**: LightWave's official Command Port
  (`lwsdk.LWCommandPort`), a plain UDP, one-way, fire-and-forget channel -
  there is no delivery or ordering guarantee, and no confirmation
  LightWave actually accepted a given command, only that it was sent.
  Layout listens on `9735`, Modeler on `9736` by default.
- **MCP server ↔ LightWave (reads)**: the native Command Port is
  write-only, so reads go through a custom Master plug-in
  (`lw_mcp_ring.py`, class `LWComRing`) that this repo installs into
  Layout - see step 2 of [GETTING_STARTED.md](GETTING_STARTED.md#quick-start).

## LightWave Command Port

| Component | Purpose |
| --- | --- |
| Layout | Scene orchestration, hierarchy/IK/bone rigging, cameras, lights, surfaces, animation, rendering. |
| Modeler | Mesh editing - writes only; reads are a confirmed dead end (see the Modeler notes above). |

## Detailed Tool Notes (confirmed-live findings & caveats)

Everything below is the full write-up behind the tool table above -
what was actually confirmed live against a running LightWave 2019.1.5
session (screenshots, Cmd History, and LightWave's own error dialogs as
ground truth), every real precondition found, and every gap that's still
open. See `PLAN.md` for the complete build log
this is distilled from.

**Layout writes**
- `lw_create_null` - sends `AddNull`, confirmed to create a real item.
- `lw_load_object(filename)` (ROADMAP2.md item 2) - loads a real mesh
  object (`.lwo`) into the scene via the native `LoadObject` command,
  closing this connector's biggest capability gap up to this point:
  previously only Nulls could be created directly in Layout, and real
  geometry needed a separate Modeler round-trip. Confirmed live:
  loading a small rig-part `.lwo` produced real triangle geometry
  visible in the viewport and a working item (`connector_01` appeared
  in `lw_get_scene_info`, `lw_get_transform` returned a valid
  position). `filename` must be an absolute path readable by the
  LightWave process.
- **Scene file I/O** (ROADMAP2.md item 3) - `lw_save_scene_as(filename)`,
  `lw_load_scene(filename)`, `lw_clear_scene()`, `lw_save_object(name,
  filename)`. Confirmed live end to end: saved a real scene, verified
  its file content referenced the actual items with correct numeric
  IDs, cleared the scene, reloaded it, and confirmed every item came
  back. Loading from outside LightWave's configured Content Directory
  used to pop a blocking "Change Content Directory?" dialog a one-way
  command can't dismiss (answering "No" still let the scene load, but
  needed a human present) - **now solvable**, see
  `lw_set_content_directory` below (ROADMAP3.md item 1).
  `lw_save_object` has a real, documented limitation: for a freshly
  loaded multi-layer object (via `lw_load_object`), `SelectItem` by
  name or by its regular numeric ID may not switch the current object
  the *first* time this session - a real manual click was needed
  once before automation-only selection became reliable for that
  object. See `PLAN.md` "Scene file I/O" for the full investigation.
- `lw_run_command` - generic passthrough to any of the ~800 native
  commands in `lwcommandport/layout/__init__.py`. One-way, no
  confirmation LightWave accepted it, just that it was sent.
- **Per-channel motion options** (ROADMAP4 category 3) - `lw_get_motion_options`,
  `lw_set_channel_limits`, `lw_set_channel_controller`,
  `lw_set_channel_stiffness`, `lw_set_pivot`. `channel` is X, Y, Z, H, P, B, SX, SY or SZ.
  Each write reads the item first, sends, reads it again and reports an error if the
  read-back differs. Not wrapped: `*Transform` and `*Follow` (no effect found),
  `Record*` (side effects), see PLAN.md "Per-channel motion options".
- **Compositing images** (ROADMAP4 category 10) - `lw_load_image`, then
  `lw_set_compositing_image(slot, image)` with an Image Editor name from `lw_get_images`.
  A name LightWave does not know silently clears the slot, so the tool checks the name
  first. The key, clip colors and dissolve only exist once a foreground image is set, the
  fader alpha once a foreground alpha image is set, and the clip colors only take while the
  key is on; `lw_set_foreground_options` refuses each of those cases before sending. The
  dissolve and clip colors are fractions (0-1), not percent or 0-255. Setting the foreground
  image again resets the key. `lw_clear_scene` does NOT empty the Image Editor or the
  compositing slots: use `lw_remove_image` and `lw_set_compositing_image(..., "none")`.
  `ChangeClipType` is not wrapped (see PLAN.md "Compositing images").
- **Plug-in settings** (ROADMAP4 category 14) - `lw_get_plugin_settings` saves a copy of
  the scene to a temporary folder, finds the plug-in's `Plugin <class> <n> <name>` block
  (n is the same index `lw_get_item_plugins` reports) and returns its lines, then deletes
  the copy. The lines are private to each plug-in: Oscillator saves a `Channels` header
  and rows, Jolt bare numbers, Tonemap and GroundFog structured text or numbers.
  Compare before and after a change made in Layout to learn what a line is.
  `lw_set_plugin_settings` writes it back: it replaces the block's lines (same count) in a
  saved copy and loads that copy, since LightWave has no command that sets a plug-in's data.
  It points the Content Directory at the copy's folder for the load and puts it back, and
  answers the "save the modified scene?" prompt with AutoConfirm (that discards nothing: the
  copy holds the unsaved changes). Afterwards the scene's filename is the temporary copy, so
  use `lw_save_scene_as` before saving; Layout's undo history should be treated as lost.
  A plug-in may refuse or normalise a value you write; the read-back then differs and the
  tool returns an error with what the scene holds.
- **Plug-ins and servers** (ROADMAP4 category 9) - `lw_get_item_plugins`,
  `lw_list_plugins`, `lw_apply_plugin`, `lw_remove_plugin`,
  `lw_set_plugin_enabled`, `lw_reorder_plugin`,
  `lw_set_plugin_description`, `lw_activate_master`, `lw_remove_master`,
  `lw_add_plugins`, `lw_flush_unused_plugins`. The class names are the SDK's:
  DisplacementHandler, ItemMotionHandler, CustomObjHandler and
  ObjReplacementHandler belong to an item; ImageFilterHandler,
  PixelFilterHandler, VolumetricHandler and EnvironmentHandler belong to the
  scene (leave `item` empty). Indexes are 1-based and shift when an earlier
  plug-in is removed. A plug-in is applied with its default settings and its
  panel is never opened. Plug-in names containing spaces are refused (the
  Command Port can't quote). `lw_add_plugins` has no undo: a registered
  plug-in stays registered until Layout restarts. Reads need the ring
  reloaded (two new handlers). Not wrapped: `EditServer` (opens the
  plug-in's panel), `Generics`, `SaveServerDataByItemID` and
  `LoadServerDataByItemID` (wrote nothing).
- **Scene and object file I/O** - `lw_save_scene_copy`,
  `lw_save_scene_legacy`, `lw_save_scene`, `lw_revert_scene`,
  `lw_export_object`, `lw_set_obj_export_scale`,
  `lw_toggle_obj_export_option` (ROADMAP4 category 8). The tools check the
  file on disk, so they need the MCP server on the same machine as Layout
  (they say so otherwise). Overwriting is refused unless `overwrite=True`
  (then `AutoConfirm 1` answers Layout's prompt and is switched back). OBJ
  paths must not contain spaces. `lw_revert_scene` refuses a scene that is
  outside the Content Directory (Layout would ask to change it).
  Not wrapped: `LoadFromScene` (a panel; `lw_load_from_scene` does the same
  without it), `SaveAllObjects` (an "Are you sure"
  dialog), `SaveFrozenLwo`/`SaveFrozenWavefrontObj` (wrote empty meshes).
- **Global render settings** - `lw_get_render_globals`,
  `lw_set_global_render_settings`, `lw_set_render_flag` (ROADMAP4 category 7).
  `RayTraceTransparency`, `RayTraceOcclusion` and `LimitDynamicRange` are
  real toggles that ignore their argument (the tool reads the state and
  only sends when it differs); `UseZMinimumMaximum`, `DepthBufferAA` and
  `PixelFiltersMT` take a 0/1 argument (the stub declares none for the
  first). `SkySqueezeColor`/`GroundSqueezeColor` are misnamed: they take
  ONE number, the squeeze. `AmbientOcclusionShadows`/`Range`,
  `CacheRadiosity`, `DitherIntensity`, `DefaultDitherIntensity`,
  `HDRFilter`, `EnableMipMapping`, `UseBackgroundColor` and
  `BackgroundColor` showed no readable effect.
- **Camera properties** - `lw_get_camera_properties`,
  `lw_set_camera_properties`, `lw_set_camera_flag` (ROADMAP4 category 6), by
  camera NAME; `lw_set_camera` still owns zoom, f-stop, aperture and shutter.
  Several commands only apply when a switch is on, and without it LightWave
  raises a BLOCKING dialog, so the tool refuses them instead: `focal_distance`,
  `diaphragm_sides`, `diaphragm_rotation` need depth of field (as does
  `f_stop`); `blur_length` (and the shutter values) need particle or motion
  blur; `eye_separation` needs stereo; `convergence_point`/`convergence_toe_in`
  need stereo and use-convergence-point; `region` needs limited region. Turn
  them on with `lw_set_camera_flag` first. `MotionBlurPasses` with no
  argument opens a numeric requester that blocks Layout (the stub defines it
  with no argument); blur passes are set with `MotionBlurSubFrames`.
  `NoiseSampler`, `EnhancedAA`, `SoftFilter` and `StereoTrackedEye` have no
  readable effect.
- **Light properties** - `lw_get_light_properties`, `lw_set_light_properties`,
  `lw_set_light_flag` (ROADMAP4 category 5), by light NAME. The read is
  `LWLightInfo`; cone angles come back in degrees. `ShadowType` is 0 off / 1
  raytrace (2, shadow map, does nothing in 2019, and the `ShadowMap*`/
  `CacheShadowMap` commands showed no effect). `LightEdgeAngle` and
  `LightConeAngle` are degrees. The eight toggles - `AffectDiffuse`,
  `AffectSpecular`, `AffectOpenGL`, `VolumetricLighting`,
  `LightVisibleToCamera`, `LightCastsShadows`, `LensFlare`, `LightUseNodes` -
  flipped their flag every time on distant, point, spot and area lights;
  the affect_* ones are stored as `no_*`. `LensFlare` is the real lens flare
  toggle (`LightLensFlare` does nothing). `LightSamples` and
  `EnableLensFlares`/`SetFlareIntensity` had no readable effect.
  `DoubleSidedAreaLights` and `AffectCaustics` are "Unknown command" in
  2019.1.5.
- **Object properties** - `lw_get_object_properties`,
  `lw_set_object_properties`, `lw_set_object_flag` (ROADMAP4 category 4), all
  by object NAME. The read is `LWObjectInfo`; the writes were each checked
  against it. `ObjectDissolve` and `FogLevel` are fractions 0-1;
  `PolygonEdgeZScale` is 0-1 (larger values clamp to 1);
  `PolygonEdgeFlags` is a bitmask (the tool takes named edge options);
  `PolygonEdgeThickness` takes silhouette, unshared, crease, surface,
  other, patch, intersection; `SubPatchLevel` and `MetaballResolution` take
  (display, render). `LineThickness` also sets the particle head and tail.
  Some settings only apply once something else is on, otherwise LightWave
  shows a warning (a blocking dialog at Medium): `MatteColor` needs the
  matte, `MaxDissolveDistance` needs distance dissolve,
  `ShrinkEdgesNominalDistance` needs shrink edges, `PolygonEdgeColor` and
  `PolygonEdgeZScale` need an edge option on - the tools refuse these
  first. The ten toggles are argument-less: each flipped its flag every time,
  so `lw_set_object_flag` reads the state and only toggles when needed.
  Not covered: `BumpDisplacementOrder`, `DisplacementMapOrder`,
  `SubdivisionOrder` and `PolygonSize` (no visible effect at any value
  tried), `ShadeEdges` (toggles something the read can't see),
  `MorphSurfaces`/`MorphMTSE` (real toggles, but a dialog unless the
  object has a morph target and Morph Amount above 0%), and `SubPatchUV`
  ("Unknown command" in 2019.1.5).
- **Time and keys** - `lw_get_scene_timing`, `lw_go_to_frame`,
  `lw_set_scene_timing`, `lw_delete_key`, `lw_set_auto_key`. `NextFrame`/
  `PreviousFrame` move one frame whatever the Step field says;
  `NextKey`/`PreviousKey` follow the current item's keys and wrap around.
  `DeleteKey` takes SECONDS, not frames (`DeleteKey 30` removed the key at
  30 s = frame 900), so the tool converts with the frame rate. `AutoKey 0/1`
  is the Auto Key checkbox: off, moving an item made no key; on, it made
  one. Changing the frame rate leaves the playhead's frame number alone.
- **Transforms and keys** - `CreateKey` takes SECONDS (like `DeleteKey`), so
  `lw_set_keyframe` converts the frame with the frame rate; before that fix
  it left a stray key at `frame` seconds on every channel. With Auto Key
  off, a changed position/rotation/scale is only a temporary value, lost
  when the playhead moves, so `lw_offset_item` creates a key. `AddScale`
  adds, it doesn't multiply. Parent in Place is on in this install's
  Preferences, so `ParentItem` (`lw_set_parent`) rewrites the child's local
  rotation and scale to keep it where it was.
- **Motion files** - `lw_save_motion` / `lw_load_motion` (`SaveMotion` /
  `LoadMotion`): a keyed null saved a 948-byte LWMO file, and loading it onto
  another null reproduced its keys.
- **Animation curves** - `lw_get_curves` / `lw_set_curve`. There is no command
  that reads a key, so both save the item's motion and read the file;
  `lw_set_curve` edits it and loads it back with `LoadMotion`. So they select
  the item and need LightWave on the same machine. A key's shape governs the
  segment arriving at it. Cameras have no scale channels. `SetTCB` is not
  used: it acts only at the current frame and on whichever channels the
  current tool picks.
- **Envelopes on settings** - `lw_add_envelope`, then `lw_set_envelope_key`;
  `lw_get_channels` shows the keys. Keys are written by the ring through the
  SDK (reload the ring after updating it). Values are LightWave's internal
  ones: colour 0-1, percentages as fractions (100% = 1.0), angles in radians. Once a setting has
  an envelope, `lw_set_light` and `CreateKey` make no key on it.
- **Per-item settings** - `lw_get_item_state` / `lw_set_item_state`, read
  through the ring (reload it after updating). Visibility has eight modes for
  an object and visible/hidden for a light or camera. Colors are 1-14; 0 is
  refused because it opens a color picker, and an item's default custom color
  can't be restored.
- **Reads wait after a command** - a ring read sent straight after a command
  crashed Layout in one repeatable sequence, so the server waits until 1 s has
  passed since its last command before reading. See `PLAN.md` "Crash after a
  write then a read".
- **Selection and deleting** - `lw_select`, `lw_delete_item`,
  `lw_clear_items`. Selection is kept per kind: a current object, light and
  camera are all selected at once and selecting an object leaves the others.
  `SelectByName` works on all three kinds; a missing name does nothing. The
  `SelectAll*` commands add to the selection; the relative ones (parent,
  child, siblings, first/last/next/previous) replace it. `SelectAllBones`
  pops "There are no bones in the current object" when there are none, so
  the tool refuses without bones in the scene. Deleting is `SelectItem <id>`
  then `ClearSelected` (which, despite sitting with the select commands,
  deletes one item). It asks for confirmation, so the tools turn
  `AutoConfirm` on for the call and off again (assumed to start off).
  Deleting an object deletes its children too. The only light or camera
  can't be deleted - Layout pops "There must be at least one light/camera
  in the scene" - and the tool refuses first. `ClearAllLights`/
  `ClearAllCameras` keep the first of each; `ClearAllBones` only clears the
  current object's bones.
- **Items: create, clone, rename, light type** - `lw_add_item`,
  `lw_clone_item`, `lw_rename_item`, `lw_set_light_type`. Each reads the
  scene back and reports what changed. LightWave keeps names unique within
  a kind: a clash (creating, cloning or renaming onto a used name) renames
  BOTH items with (1)/(2) suffixes, while an object and a light can share a
  name. `Rename` and `Clone` act on the current item, so both tools select
  by numeric ID first; bones are renamed by the ID `lw_get_hierarchy`
  reports. Raw `AddLight` is not offered: it wants a light plug-in name, and
  anything else makes a broken light (type -1) plus a blocking "Plug-in
  Missing" dialog.
- **Undo and Redo** - `lw_undo` / `lw_redo` send Layout's own `Undo` / `Redo`. Confirmed
  live for moves and keys (`lw_offset_item`). Item creation and deletion sent over
  the Command Port are not on the undo stack, so an undo after them skips them and
  undoes whatever came before. With nothing left to undo, Layout undoes the ring
  being added as a Master Plugin, which switches the read path off; the result
  says so (`ring_alive: false`) and the ring must be re-added by hand. Use one step
  at a time and read the scene after each. The stack depth can't be read.
  Live trials of 20+ edit types: only moves and keyframes are on the stack. Light,
  camera and object properties, timing, render settings, parent, rename, clone,
  channel limits, pivot, plug-in apply, bones, compositing slots, surfaces and node
  graphs are not, so an undo after them reverts an older step instead. To take one
  of these back, set the old value again.
- **Render windows** - while Layout's Render Status window (or its question about
  the Image Viewer) is open, every tool that sends a command refuses with "nothing
  was sent". Commands sent then would run after it closes, partly on the wrong item.
  Reads still work. `lw_abort_render` is let through.
- **Light nodes** - every node tool takes `surface="light:<light's name>"`. The
  root node is "Light Shader" with the inputs Illumination Color, Luminaire
  Color and Volumetric Color; they count while `lw_set_light_flag(light,
  "use_nodes", True)` is on.
- **Lens flares** - turn a light's flare on with `lw_set_light_flag(light,
  "lens_flare", True)`, then use `lw_set_lens_flare`. Layout saves the settings as
  lines in the scene file, which is how they are read and confirmed. The 16
  reflection elements and the element shape are shared by every light in the scene.
  `FlareOptions` (opens the panel) is not wrapped.
- **Preferences** - `SaveConfig 0 "<file>"` writes the live preferences to a text
  file (plus keys and menus configs beside it); the tools read and confirm settings
  from it without touching your own config files. The no-argument `AutoSaveObj` and
  `AutoSaveScene` open an On/Off requester that blocks Layout, so the tools always
  send a value. `ImageCacheMaximum` does nothing until `ImageCacheEnable` is on
  (the status bar says so). Not wrapped: `DefaultKeyframe`, `UseCustomPaths` and
  `InitialKeyframePerScene` showed no effect; `LoadConfig` and `ExportSceneInfo`
  were not tried.
- **Previews** - only the frame range is wrapped (`lw_get_preview_range`,
  `lw_set_preview_range`); Layout saves it in the scene, which is also how it is
  read back. `MakePreview` opens a Make Preview requester (OK needed) and then a
  Preview Playback Controls panel (End Preview needed), so it can't run unattended.
  `PlayPreview` with no preview in memory opens a Yes/No dialog even at Alert Level
  Low. `PreviewFrameRateScale` and `PreviewScaleLevel` change nothing visible.
- **Dialog handling** - `lw_set_dialog_handling(alert_level=, auto_confirm=)`
  wraps `AlertLevel` (the Alert Level dropdown on Preferences > Display;
  0 = High, 1 = Medium, 2 = Low) and `AutoConfirm`. At Low an error such as
  "option does not apply to the current light type" shows as a red message in
  the status bar instead of a blocking dialog (at Medium and High it blocks);
  the "Change Content Directory?" question is not affected. `AutoConfirm 1` stops that
  question and answers Yes, so the load also moves the Content Directory.
  Neither setting can be read back, and both are Preferences that persist.
- `lw_set_content_directory(path)` (ROADMAP3.md item 1) - wraps the
  native `ContentDirectory(dirname)` command. Confirmed live this fully
  closes the Content Directory dialog gap noted above: called with the
  target path, then reloaded the exact scene/path combination that
  previously triggered the dialog - it loaded silently instead, with
  `lw_get_scene_info` confirming every item came back intact. Call once
  per session before loading from a path outside whatever Content
  Directory LightWave started with.
- `lw_set_content_type_directory(content_type, dirname)` (ROADMAP3.md
  item 1 follow-up) - wraps `ContentTypeDirectory(type, dirname)`, the
  per-content-type sub-path buttons in Preferences > Paths ("Scenes",
  "Objects", "Images", etc.). All 18 settable types confirmed live
  by setting a test folder, reading it back with the new
  `lw_get_content_directories()` (the SDK's Directory Info global), and
  restoring it. Four panel labels differ from the internal name and are
  translated ("Color Tables" -> ColorTables, "Vertex Cache" ->
  VertCache, "Grid Cache" -> GridCache, "Backup Directory" -> Backup).
  Output Directory and Animations are silently ignored by the command,
  Hierarchies follows Scenes, and setting Image Cache pops a modal
  dialog that blocks Layout - the tool refuses all four. Changing a folder by hand logs no
  command. See `PLAN.md` "Content type directories".
- `lw_set_keyframe(name, frame, position, rotation, scale)` - wraps the
  common by-hand animation sequence (select, go to frame, set
  transform, create key) into one call. Confirmed live: two keyframes
  on a Null produce real interpolated motion, not just two writes.
  `rotation` is in **degrees**, and `lw_get_transform` and the other read
  tools report rotations in degrees too (the SDK's radians are converted).
- `lw_add_to_selection(item)`, `lw_remove_from_selection(item)`
  (ROADMAP2.md item 6) - add/remove one item from a real multi-item
  selection without disturbing the rest. Confirmed live end to end (by
  name, through the numeric-ID resolver): `lw_get_selection` correctly
  showed two Objects `selected: true` simultaneously, matching a Scene
  Editor screenshot with both rows highlighted. The earlier
  suspicion that `AddToSelection` "does nothing" was a broken-read
  artifact (checking `flags() & LWITEMF_SELECTED`, not
  `LWItemInfo().selected()`), not a real bug. **Real limitation
  confirmed live:** this does not enable batch writes - a write command
  sent afterward (`AddPosition`) only affected the single most
  recently-touched item, not every item shown as selected. Every write
  tool in this connector still needs its own per-item loop; these two
  tools are for representing/building a selection state, not batching
  writes. See `PLAN.md` "Multi-item / bulk selection investigation" for
  the full investigation.

**Layout reads** (all via `LWComRing`, see step 2 of [GETTING_STARTED.md](GETTING_STARTED.md#quick-start))
- `lw_ping`, `lw_get_scene_info` - round trip + live item list.
- `lw_get_selection` - every item's name/type/selected state.
- `lw_get_camera_info`, `lw_get_light_info` - resolution, focal length,
  f-stop, FOV, zoom, shutter open/efficiency/rolling-shutter skew /
  type, falloff, color, intensity, range.
- `lw_get_transform` - position/rotation/scale via `LWItemInfo.param()`.
- `lw_get_surface_info` - color, diffuse, luminosity, specularity,
  glossiness, reflection, transparency, smoothing via `LWSurfaceFuncs`.
- **Node graphs** (ROADMAP3.md item 2) - `lw_get_surface_nodes(surface)`
  lists every node in a surface's graph (confirmed live: even a
  "Standard"-material surface never manually node-edited already has an
  implicit "Surface"/"Input"/"Standard (1)" graph - LightWave's nodal
  architecture underlies every surface). `lw_get_node_inputs(surface,
  node)` lists a node's real parameter names (confirmed live: all 27
  real Principled BSDF parameters, matching the UI exactly) - but not
  values, since `LWNodeInputFuncs.evaluate_scalar/evaluate_vector` both
  need shading context this connector can't supply outside a render.
  `lw_get_node_values(node)` reads them instead from the saved graph
  (see "Node Editor writing" below). `lw_get_node_channel(surface,
  node, channel)` reads an enveloped parameter's keyframe data -
  confirmed live end to end (Roughness read back as `0.1`, matching the
  UI's "10.0%").
  See `PLAN.md` "Node Editor / PrincipledBSDF nodes" for the full
  nine-step staged investigation, including a real dead end
  (`LWBSDFFuncs` turned out to be a shader-plugin-authoring API, not a
  way to read an existing node's parameters).

  **Node Editor writing - nodes can be added, removed, moved, wired and
  given input values.** `lw_add_node`, `lw_remove_node`,
  `lw_move_node`, `lw_connect_nodes`, `lw_disconnect_nodes`,
  `lw_get_node_values` and `lw_set_node_input` all work
  by saving the surface's whole node graph as ASCII
  (`LWFileIOFuncs.openSave` + `LWNodeEditorFuncs.save`), editing the
  text - its `{ Connections }` block names every wire by node and socket
  name, and a new node is a short block with empty data that picks up
  the node type's own defaults - and loading it back (`openLoad` +
  `load`), then saving once more to report what LightWave actually has.
  Input values are plain text in each node's block too, in LightWave's
  internal units (Percent as a fraction, Color as 0-1 per channel,
  Distance in metres). Confirmed live end to end: added a Principled
  BSDF, wired it into Surface > Material, set its Color to red and
  Roughness to 35%, and the Surface Editor showed exactly that.

  The obvious SDK calls (`addNode`, `connect`, `destroyNode`, `setXY`) are
  deliberately NOT used. `addNode` creates a
  node that looks normal but poisons the graph: a later `load` of it
  never returns, wedging the connector until Layout restarts.
  `connect` made the connection but froze Layout's UI all three times
  it was tried - plausibly the same `addNode` nodes' fault. Known
  limitations: an open Surface Editor only shows changes after being
  closed and reopened, and node coordinates are only approximate (see
  `lw_move_node`).

  **CRITICAL, confirmed live: an invalid `node_type` freezes Layout.**
  `lw_add_node("CONNECTOR", "Constant")` - a category heading in the
  Node Editor's "Add Node" browser, not a node type - popped a real,
  modal "Plug-in Missing: No plug-in of type NodeHandler found with
  name Constant" dialog that froze Layout until a human clicked "No"
  (recovered cleanly, no corruption). `node_type` must only ever be an
  exact `server_user_name` already confirmed via `lw_get_surface_nodes`
  on a real existing node - never a category name, never a guess. See
  `PLAN.md` "Node Editor writing" for the full investigation.
- `lw_get_hierarchy` - every item's parent, plus IK target/goal/pole,
  by name. Useful before rigging on top of something already parented.
  **Now also walks bone chains within each object** (`LWItemInfo.first(
  LWI_BONE, object)`/`next()`) - confirmed live and safe against a real
  2-bone chain. `LWChannelInfo`/`nextGroup` also crashed Layout outright
  once (see `PLAN.md` "LWChannelInfo crash") - since resolved, see
  `lw_get_channels` below. Bones don't need a real mesh object to test
  against - `AddBone`/`AddChildBone` attach directly to a Null.
- `lw_get_channels(name)` (ROADMAP2.md item 9) - an item's real keyframe/
  envelope structure: which channels exist (Position.X, Rotation.H,
  etc.) and every keyframe's frame, value, and interpolation shape.
  Closes the last gap `lw_get_transform`'s single-point-in-time
  evaluation always had. Root-caused this project's one confirmed real
  crash in the process: the original `LWChannelInfo().nextGroup()` crash
  had passed an item's own ID as the argument, when
  `LWItemInfo().chanGroup(item)` was the correct one all along - found
  via an unrelated introspection dump, confirmed safe via the same
  staged, explicitly-approved, one-call-at-a-time discipline
  `lw_get_hierarchy`'s bone traversal used. Confirmed live two ways: a
  static Null showed all 9 channels with one implicit key each at frame
  0 (real LightWave defaults); a Null keyframed at frames 0 and 30
  showed the real multi-key data plus a stray key at frame 900 on every
  channel. That was a bug in `lw_set_keyframe`, not LightWave behaviour:
  `CreateKey` takes seconds and was given the frame (fixed; see PLAN.md
  "Animation and motion, part 2").
  `shape` is the raw `LWKEY_SHAPE` integer (no confirmed name mapping
  established). See `PLAN.md` "Keyframe/envelope reading" for the full
  staged investigation.
- `lw_get_current_time` - the live playhead's frame and time (seconds).

  **Formerly a known limitation, now solved:** camera/light/transform
  animatable values (`lw_get_camera_info`/`lw_get_light_info`/
  `lw_get_transform`) used to be hardcoded to `time=0.0` (scene start)
  instead of LightWave's live playhead. Fixed via `lwsdk.LWTimeInfo()`
  - confirmed live: keyframed a Null at frame 0/frame 30, moved the
  playhead to frame 15 with `GoToFrame`, and `lw_get_transform`
  correctly returned the interpolated frame-15 position instead of the
  frame-0 default. See `PLAN.md` for the full investigation.

**Render / camera automation**
- `lw_set_camera_resolution(width, height)` - wraps `FrameSize` (a
  scene-wide render global, not literally per-camera despite the name).
- `lw_set_camera(camera, zoom_factor=, f_stop=, aperture_height=,
  shutter_open=, shutter_efficiency=, rolling_shutter=)` (ROADMAP2.md
  item 4) - the write-side counterpart to `lw_get_camera_info` (which
  was read-only until now). Same numeric-ID `SelectItem` fix as the
  item-relationship tools. Confirmed live: `zoom_factor`/
  `aperture_height` take effect immediately; `f_stop` requires Depth of
  Field enabled first (`DepthOfField()`, a toggle - LightWave pops "This
  option only applies when Depth of Field is turned on" and silently
  no-ops otherwise); `shutter_open`/`shutter_efficiency`/
  `rolling_shutter` need Motion Blur or Particle Blur enabled
  (`lw_run_command("MotionBlur", [1])`) - this was fixed after shipping:
  the bundled `lwcommandport` had wrapped `MotionBlur` with no way to
  pass an argument at all, the same class of bug as `Ring()`/
  `SetRenderDisplay()`. Confirmed live: with the fix, `MotionBlur(1)`
  correctly satisfies the precondition and all three shutter properties
  read back their previously-set values. See `PLAN.md` "Camera property
  writes" for the full investigation.
- `lw_set_light(light, intensity=, color=, falloff_type=, cone_angle=,
  volumetric_samples=, volumetric_intensity=)`
  (ROADMAP2.md item 5) - the write-side counterpart to
  `lw_get_light_info`. Same shape and numeric-ID `SelectItem` pattern as
  `lw_set_camera`. Confirmed live: `intensity`/`color` take effect
  immediately. `falloff_type` is 0 (Off) or 1 (Inv Distance^2) - the
  only two options in LightWave 2019 - and only applies to Point/Spot
  lights (LightWave pops "This option does not apply to the current
  light type" for Distant). `lw_get_light_info` reads it back
  correctly, **as long as Light Properties is closed when you change
  it**: with the panel open, the light changes but the panel gets out of
  step (stops responding) and the reading stays stale. Fixed a real duplicate-definition bug found
  in the stub: `LightFalloffType` was defined twice, and Python silently
  kept only the argument-less second copy, making the real one
  unreachable. Deliberately does **not** wrap `LightVisibleToCamera`/
  `LightCastsShadows` - both were suspected of having the same
  missing-argument bug as `MotionBlur`, but live verification (clicking
  their real checkboxes and checking Cmd History) proved they're real
  argument-less toggles with no way to set or read a known state; use
  `lw_run_command` directly for those two. Also confirmed live:
  "Visible to Camera" is disabled in the UI for Point lights, only
  usable on Spot/Distant. See `PLAN.md` "Light property writes" for the
  full investigation. `volumetric_samples`/`volumetric_intensity`
  (ROADMAP3.md item 4, gated by "Affect Volumetrics") confirmed live
  with zero precondition beyond that checkbox already being on. See
  also `lw_toggle_volumetric_lights()`, the scene-wide "Enable
  Volumetric Lights" toggle - distinct from these per-light values and
  from `lw_toggle_volumetrics`' scene Volumetrics/Fog panel.
- `lw_render_frame(frame=None)`, `lw_render_scene()`, `lw_abort_render()`
  - one-way, fire-and-forget like every command here.
- `lw_get_render_status()` - the actual point of this group: real
  completion state (`rendering: true/false`, resolution, `frame_count`)
  read from `lwsdk.IFrameBuffer` callbacks (see step 3 of [GETTING_STARTED.md](GETTING_STARTED.md#quick-start)),
  not a guess based on elapsed time. Confirmed live: resolution set,
  render triggered, status correctly went `true` -> `false` with
  matching numbers. **Multi-frame `RenderScene` progress tracking is now
  confirmed live too** - `frame_count` correctly climbs across a
  multi-frame render rather than stalling or jumping straight to done.
  One real subtlety found along the way: the real per-frame signal is
  `IFrameBuffer.begin()` (`open()`/`close()` only fire once for the
  whole render session), and `begin()` fires once per **enabled render
  buffer** per frame (Render Properties > Buffers), not once per frame
  alone - divide `frame_count` by the number of enabled buffers if an
  exact frame count matters. Also fixed a real bug: the counter was
  continuing to climb across separate renders in the same session
  instead of resetting. See `PLAN.md` for the full investigation.
- **Render output** - `lw_get_render_outputs()` /
  `lw_set_render_output(...)`, the Render Properties > Output tab, through
  `LWBufferSetGlobal` (the SDK's buffer set). No Layout command sets these:
  `SaveRGB`/`SaveRGBPrefix` sent with arguments changed nothing, and editing
  the tab by hand logs nothing in Cmd History. Confirmed live: after setting
  a path, filename and `LW_PNG24(.png)`, `lw_render_scene(auto_frame_advance=True)`
  wrote 96 valid 800x600 PNGs (`mcp_test_000.png` onward). `lw_render_frame`
  writes no file, with Save on or off. A buffer with no `file_format` saves
  nothing. With Auto Frame Advance off, `lw_render_scene` stops at a status
  window after frame 0 and waits for a click. Empty strings put a path or
  format back to its default. Close Render Properties before writing: the
  open panel's behaviour wasn't tested.
- **Multi-Layer output and custom buffers** - `lw_set_scene_output(...)`
  sets the scene's Multi-Layer EXR output (confirmed by a two-frame render)
  and `lw_add_custom_buffer(name)` adds a buffer to the list. With Auto Frame
  Advance on and a render display set, a render can first ask "Turn off
  render display?" (Yes/No, shown even at Alert Level Low); nothing renders
  until someone answers.
- **Colour space** - `lw_get_color_space()` /
  `lw_set_color_space(...)`, the Edit > General Options > CS tab.
  Commands from Cmd History; several don't match their labels (Picked
  Colors is `ColorSpaceSurfaceColor`, Display is `ColorSpaceViewer`,
  Default Final Render is `ColorSpaceOutput`), and every one takes its
  value although the stubs declare none, so they're sent raw. Names are
  checked case-insensitively against LightWave's live list (Linear,
  sRGB, rec709, Cineon, ciexyz; alpha slots only the first three)
  before sending, and everything is read back via LWColorSpaceFuncs -
  except Default Buffer, whose reader returns nothing. These are
  preferences and didn't survive a Layout restart in testing.
- **Render tab quality settings** - `lw_get_render_options()` /
  `lw_set_render_options(...)`: raytraced shadows/reflection/refraction,
  ray/transparency/reflection/refraction recursion limits, diffuse
  bounces, reflection/refraction/SSS samples, ray precision, polygon
  intersection mode, noise filter and despike. This install's renderer
  dropdown only offers VPR, so there's no engine to switch; these are
  the speed-vs-quality controls instead. Every command was found and
  confirmed via Cmd History, and every readable value is read back.
  Two surprises: `RenderAlgorithm` is the Polygon Intersection Mode
  (Fastest/Watertight/Double Precision), not a render engine; and the
  GPU noise filter pops a modal "A supported GPU is not available"
  error on this machine, so the tool only offers Off and CPU. Ray
  precision, polygon intersection, noise filter and despike can't be
  read back.
- **Antialiasing** - `lw_get_antialiasing(camera)` /
  `lw_set_antialiasing(camera, min_samples=, max_samples=,
  adaptive_sampling=, adaptive_threshold=, filter_radius=)`, the
  sampling block of Camera Properties. Confirmed live end to end,
  checked against both the UI and Cmd History. The real command names
  came from Cmd History, not the obvious stubs: Minimum/Maximum Samples
  are `MinAntialiasing`/`MaxAntialiasing`, Filter Radius is
  `Oversampling`, and Adaptive Sampling is a bare `AdaptiveSampling`
  toggle - so the tool reads the current state and only toggles when it
  differs. Every call reads all values back (LWCameraInfo per camera,
  LWSceneInfo for adaptive sampling/threshold/filter) and returns them.
  With adaptive sampling off, LightWave renders at the minimum sample
  count. The reconstruction filter (Render Properties > Buffers) is
  read-only: changing it by hand logs no command.
- **Render Globals / GI quality settings** (ROADMAP3.md item 3) -
  `lw_set_render_globals(threads=, tile_size=)`, `lw_toggle_global_
  illumination()`, `lw_set_gi_interpolated(enabled)`,
  `lw_get_object_gi(item)`, `lw_set_object_gi(item, ...)`. Closes the biggest remaining
  "can trigger renders but can't configure them" gap. `threads`/
  `tile_size` confirmed live with zero preconditions - `threads` even
  auto-unchecked "Automatic Multithreading" as a side effect.
  `lw_toggle_global_illumination` confirmed live as a real
  argument-less toggle for "Enable GI". `lw_set_gi_interpolated(1)`
  confirmed live to check the "Interpolated" checkbox. Angular
  tolerance, which the old `lw_set_gi_radiosity_tolerance` could never
  set, turned out to be a **per-object** setting: Object Properties >
  Global Illum has its own "Global Illumination Mode" (Use Global /
  Monte Carlo Brute Force / Monte Carlo Interpolated - the "Monte Carlo
  Interpolated" that LightWave's error message names), and the whole
  `ObjGI*` command family acts on the selected object.
  `lw_set_object_gi(item, mode=, angular_tolerance=, brute_force_rays=,
  primary_rays=, secondary_rays=, min_pixel_spacing=,
  max_pixel_spacing=)` replaces it: it selects the object by ID,
  checks the two preconditions LightWave enforces with modal error
  dialogs (Enable GI on; the interpolated settings need mode
  "interpolated", `brute_force_rays` needs "brute_force") and refuses
  instead of sending, then reads everything back via
  `lw_get_object_gi`. Tolerance is in plain degrees - Cmd History shows
  it as 1 - cos(angle), but that's only how it's logged. All values
  confirmed live against the read-back and the Object Properties panel.
  `ObjGIMissingSampleRays` isn't offered: LightWave drops it without
  logging it, and it isn't on the tab. `EnableRadiosity1` (a sibling
  of the wrapped `EnableRadiosity0`) is definitively resolved as
  non-existent: calling it live popped LightWave's own error dialog,
  "Unknown command: 'EnableRadiosity1'" - proof, not a guess, that
  2019.1.5's command parser doesn't recognize it at all despite the
  bundled stub defining it (likely generated against a different
  LightWave version). Left permanently unwrapped.

  **Real operational finding**: sending several of these tools together
  in one parallel batch caused `RadiosityInterpolation` to log the wrong
  value and `ObjGIRadiosityTolerance` to vanish from Cmd History
  entirely - a UDP packet-reordering/loss artifact of the one-way
  Command Port under concurrent load, not a bug in the tools (re-sending
  the same call alone, sequentially, worked correctly). Verify important
  settings via a screenshot/read after a batch of parallel writes rather
  than trusting every "sent" response at face value. See `PLAN.md`
  "Render Globals / GI / quality settings" for the full investigation.
  Bonus: `SetRenderDisplay` turns out to be scriptable after all
  (`lw_run_command("SetRenderDisplay", ["LW MCP Render Monitor"])`) -
  a wrapped-method bug, not a real LightWave limitation.
- **Scene environment/atmosphere** (ROADMAP3.md item 4) -
  `lw_set_backdrop(color=, zenith_color=, sky_color=, ground_color=,
  nadir_color=)`, `lw_toggle_gradient_backdrop()`,
  `lw_toggle_volumetrics()`, `lw_toggle_volumetric_lights()`,
  `lw_get_fog()`. `Backdrop()`
  (despite the central-looking name) turned out to just be a panel-opener
  like `SurfaceEditor` - opening Effects > Backdrop logged it bare, not a
  setting. `GradientBackdrop` confirmed a real toggle; all five
  backdrop colors confirmed live with real color swatches -
  `BackdropColor`/`SkyColor` (red, then green), and with Gradient
  Backdrop on, `zenith_color`/`ground_color`/`nadir_color` sent together
  correctly showed yellow/magenta/cyan. Fog lives under Render
  Properties > Volumetrics
  (not the "Legacy Volumetrics" Effects tab, which turned out to be an
  unrelated plugin-based system - Ground Fog/HyperVoxels/PixieDust) -
  `EnableVolumetrics` confirmed a real toggle that gates the *entire*
  Fog panel as a precondition, same shape as DOF/Motion Blur.
  `lw_toggle_volumetric_lights()`
  wraps the scene-wide `EnableVolumetricLights` toggle, confirmed real
  via a new definitive test (see "Methodology" note below), distinct
  from per-light `volumetric_samples`/`volumetric_intensity` on
  `lw_set_light` and from this section's scene Volumetrics/Fog panel.

  **Methodology finding**: `EnableVolumetricLights` initially looked
  suspicious because Cmd History logged it as `EnableVolumetricLights
  0`/`1` alternating with each bare call, resembling the
  `UnseenByAlphaChannel` missing-argument bug from item 5. A more
  definitive test resolved it: passing an explicit argument to the
  wrapped stub raised a Python arg-count `TypeError`
  ("takes 1 positional argument but 2 were given"), proving the stub -
  and by inference the real command - takes none. The Cmd
  History suffix turned out to be LightWave's own display convention
  for echoing a toggle's resulting boolean state, not evidence of a
  real argument on the wire. A numeric suffix in Cmd History alone is
  **not** reliable proof a command takes an argument; the arg-count
  test is.

  **Fog.** The `Fog*` commands change nothing in LightWave 2019: the panel's fog
  belongs to the Volume Integrator plug-in. `lw_set_fog` writes that plug-in's settings
  by reloading the scene from an edited copy. See `PLAN.md` "Scene-wide settings".
- **Bones by name** - the tools that read or set a transform, keys, curves, envelopes
  and motion options take a bone's name or its id. If bones of different objects share
  the name, the answer lists their ids. Other tools take a bone only by id.
- **Bones extras** (ROADMAP4 category 11) - `lw_get_bones(object)` reads what the bone
  tools set (before this, none of it could be read back); the ids it returns are what
  `lw_set_bone`, `lw_toggle_bone_flag` and `lw_set_bone_deform` take. `lw_add_bone` creates
  bones and joints, `lw_set_bone_flag` replaces blind toggling for the nine readable
  switches, `lw_set_limited_bones`, `lw_set_bone_source` and `lw_set_bone_draw_as_joint`
  cover NumLimitedBones, BoneSource and BoneMayaStyleDraw. The falloff type is one setting
  for the whole object. Not wrapped: `SkelegonsToBones` (needs skelegons from Modeler to
  test), `AddBoneRestLength` and `BoneNormalization` (no effect seen), `FasterBones` (flips
  between Full and Faster; `lw_set_bone_mode` covers it) - see PLAN.md "Bones extras".
- **Deeper bone rigging** (ROADMAP3.md item 6) - `lw_set_bone(item,
  strength=, rest_length=, rest_position=, rest_rotation=,
  weight_map_name=, falloff_type=, min_range=, max_range=)` and
  `lw_toggle_bone_flag(item, flag)` (`flag` is `"active"`,
  `"limited_range"`, `"weight_map_only"`, `"strength_multiply"`,
  `"joint_comp"`, `"joint_comp_parent"`, `"muscle_flex"`,
  `"muscle_flex_parent"`, `"bulge"`, `"bulge_parent"`, or `"twist"`) and
  `lw_set_bone_deform(item, joint_comp=, joint_comp_parent=,
  muscle_flex=, muscle_flex_parent=, bulge=, bulge_parent=, twist=)`.
  `item` must be a bone's numeric ID (from
  `lw_get_hierarchy`'s bone `id` field). Found the real UI location - a
  "Bones for &lt;object&gt;" panel reachable via the Properties button
  while a bone is current, distinct from both Motion Options (IK only)
  and the generic Modify tab. Confirmed live: `strength=0.5` showed
  "Strength: 50.0%"; `rest_length=2` showed "Rest Length: 2m";
  `falloff_type=2` (object-wide, not per-bone) changed "Inverse Distance
  ^16" to "Inverse Distance ^2"; `BoneActive`/`BoneLimitedRange`
  confirmed real argument-less toggles - a real bone defaulted to
  inactive, confirming a bone can exist and be parented while still
  off. `weight_map_name` and the `weight_map_only` toggle were later
  confirmed on a real weight-mapped mesh (`test_assets/`): turning
  "weight map only" on changed a 45-degree bend into a gentle lean, and
  switching the map from "Upper" to "Lower" straightened the top again.
  `min_range=0.5`/`max_range=3` confirmed live ("Min: 500mm"/"Max: 3m")
  once `limited_range` was toggled on first (grayed out otherwise, same
  precondition shape as DOF/Motion Blur). `rest_position=[1,2,3]`/
  `rest_rotation=[10,20,30]` confirmed live via a UI discovery: the
  "Rest Position"/"Rest Rotation" fields look like plain buttons, not
  value fields, but clicking one opens a "Set Bone Rest
  Position"/"...Rotation" requester pre-populated with the
  already-written value - a reusable confirmation technique for any
  other button-styled field. `weight_map_only`/`strength_multiply`
  confirmed real argument-less toggles via the same definitive
  arg-count test described above; `weight_map_only` has a real
  precondition, LightWave's own error dialog: "This option only applies
  when using a weight map". `BoneStrengthMultiply` maps to "Multiply
  Strength by Rest Length" (confirmed via a later full-panel
  screenshot). The muscle/joint-compensation family
  (`joint_comp`/`joint_comp_parent`/`muscle_flex`/`muscle_flex_parent`/
  `bulge`/`bulge_parent`/`twist` on `lw_toggle_bone_flag`, plus
  `lw_set_bone_deform` for their amounts) is now also confirmed live:
  `joint_comp`/`joint_comp_parent` and `bulge`/`bulge_parent` are each
  independent checkboxes, and so are `muscle_flex` ("Muscle Flexing")
  and `muscle_flex_parent` ("Parental Muscle Flexing") - each flips
  only its own box (an earlier note saying `muscle_flex` ticked both
  was wrong). `twist` only works on a **Joint**
  bone (`lw_set_bone(bone_type="joint")`, logged as `BoneType 1`); on a
  Z axis bone LightWave refuses it with "This option does not apply to
  the current bone type". Confirmed on the weight-mapped test rig:
  with WT_Upper set to Joint and its Twist checkbox on, `twist=0.5`
  showed "Twist: 50.0%". See
  `PLAN.md` "Deeper bone rigging" and "Follow-up sweep: closing the
  easy/moderate open items" for the full investigation.
- `lw_get_bone_mode(item)` / `lw_set_bone_mode(item, mode)` - the
  Bones panel's mode dropdown: "full", "full_morphed_positions",
  "faster", "limited" (`BoneMode 0-3`), set and read back. "Use Morphed
  Positions" is the second of these, not a separate checkbox, which is
  why `lw_toggle_use_morphed_positions` was refused from Faster Bones.
  All four confirmed live; the SDK header's own list (three modes) is
  out of date.
- `lw_save_endomorph(item, name)` and `lw_toggle_use_morphed_positions()`
  (ROADMAP3.md item 6 follow-up) - wrap `SaveEndomorph(name)`/
  `UseMorphedPositions()`. `SaveEndomorph` has a real, confirmed
  precondition found via LightWave's own error dialog: "Null objects
  are automatically saved with the scene" - it refuses Null objects
  outright, so the actual end-to-end bake onto a real mesh is left
  unconfirmed against this project's Null-based test rig.
  `UseMorphedPositions` is confirmed a real argument-less toggle via
  the arg-count test; its own checkbox isn't visible anywhere in
  LightWave 2019.1.5's UI (checked the full Bones panel, Motion
  Options, General Options, and Object Properties), but calling it live
  DID pop a real error dialog, "Use Morphed Positions not supported
  with the current bone mode" - closely matching a web search hit's
  LightWave 2025 documentation ("not supported with Limited Bones"),
  confirming the feature and precondition are real in
  2019.1.5 too, just gated behind a bone mode this test rig doesn't
  have. Shipped as a bare toggle with that
  caveat. See `PLAN.md` "Follow-up sweep: closing the easy/moderate
  open items" for the full investigation.
- **Morph/Endomorph control** (ROADMAP3.md item 7, the last item on
  `ROADMAP3.md`) - `lw_set_morph(item, target=, amount=)`, wrapping
  `MorphTarget`/`MorphAmount` (the classic object-to-object morph,
  distinct from vmap-based Endomorphs). No dedicated UI panel was ever
  found for this (not a Motion Modifier, no "Deform" tab in Object
  Properties) - found instead by sending `MorphAmount` directly and
  reading LightWave's own error dialog ("This option only applies when
  the current object has a morph target"), the same technique already
  used for `ObjGIRadiosityTolerance`/Fog preconditions. Confirmed live
  end to end through the actual wrapped tool: `target`/`amount` both
  logged cleanly with no error once a target was assigned first. See
  `PLAN.md` "Morph/Endomorph control" for the full investigation.

**`ROADMAP3.md` is now fully complete (all 7 items)** - see its own
"Status" section for a summary of the whole roadmap, plus its "Known
misses" and "Remaining work, ranked by usefulness" sections for what's
left and where to look first.

**Modeler**
- `modeler_run_command` - same pattern as `lw_run_command` but for
  Modeler's separate Command Port mechanism (see step 4 of [GETTING_STARTED.md](GETTING_STARTED.md#quick-start)).
  Confirmed live: `command="new"` created a real new object layer.
- Modeler **reads are a confirmed dead end** - `modeler_ping` and
  `modeler_get_object_info` will always time out. Modeler has no
  `LWComRing`-equivalent, and the network Command Port only reaches
  native/compiled commands, not Python-registered ones (confirmed three
  independent ways, including against NewTek's own bundled sample
  plug-in). See `PLAN.md`/`ROADMAP.md` item 5 - not worth retrying
  without new information (NewTek support, or a newer SDK version).

**Item relationships** - `lw_set_parent(child, parent)`,
`lw_set_target(item, target)`, `lw_set_goal(item, goal)`,
`lw_set_pole(item, pole)`, `lw_get_item_id(name)`
- fixed a real gap: `ParentItem`/`TargetItem`/`GoalItem`/`PoleItem`
  silently no-op when given an item's name instead of the plain numeric
  ID LightWave's Command Port actually expects for these specific
  commands. Two related bugs, both root-caused via Cmd History
  (Utilities → Commands → Cmd History, which logs the literal native
  command any UI action runs): (1) these commands need a numeric ID
  argument, not a name - `SelectItem` is the one exception that really
  does resolve names; (2) `SelectItem(name)` itself is only reliable
  for Objects - Camera/Light need `SelectItem` called with their own
  numeric ID too, not their name, to correctly become the "current
  item" this command family reads. Each item-type category has its own
  ID range (Objects `10000000+`, Lights `20000000+`, Cameras
  `30000000+`). `lw_get_item_id` resolves a name to its numeric ID via
  `lwsdk.itemid_to_str()`; the four `lw_set_*` tools resolve BOTH
  arguments to IDs and never trust `SelectItem`'s name resolution.
  Confirmed live: `lw_set_parent`/`lw_set_target` work for all three
  item categories (Object/Light/Camera); `lw_set_goal`/`lw_set_pole`
  confirmed too - no bones/true IK chain needed to test, since
  `goal()`/`pole()` are generic per-item properties, set and read back
  correctly on a plain Null - see `PLAN.md` for the full investigation.

**IK chain configuration** (ROADMAP2.md item 7) -
`lw_set_ik_options(item, goal_strength=, ik_fk_blending=)`,
`lw_toggle_ik_flag(item, flag)` (`flag` is `"full_time_ik"` or
`"unaffected_by_ik"`). Confirmed live on a real bone: `goal_strength`/
`ik_fk_blending` take effect immediately (Motion Options showed "Goal
Strength: 0.9" / "IK/FK Blending: 30.0%" right after sending them - the
0.0-1.0-as-percent convention already known from `lw_set_camera`'s
`shutter_efficiency`). `full_time_ik`/`unaffected_by_ik` are confirmed
real argument-less toggles (Cmd History logged them bare after
clicking the real checkboxes) with no way to read a known state back,
so `lw_toggle_ik_flag` flips rather than sets - same limitation as
`lw_set_light`'s unwrapped `LightVisibleToCamera`/`LightCastsShadows`.
"Full-time IK" is grayed out until a Goal Object is assigned
(`lw_set_goal`) - LightWave auto-checks it as a side effect of the goal
assignment, no separate command needed.

Found and fixed a real gap along the way: **bones could not be
targeted by name through this connector at all**, for reading or
writing - `lw_get_item_id`/`_resolve_item_id` only search Objects/
Lights/Cameras, never bones (a separate `LWI_BONE` traversal only
`_get_bones` performs). Fixed by having `_get_bones` report each bone's
own numeric `id` (now visible via `lw_get_hierarchy`) and by having
`_resolve_item_id` pass a purely numeric `item` string straight through
instead of always searching for it by name - so a bone's ID, once known
via `lw_get_hierarchy`, can be fed directly into any tool built on
`_resolve_item_id`. Confirmed live: bones have their own ID range,
`40000000+`, distinct from Object/Light/Camera's
`10000000+`/`20000000+`/`30000000+` - `lw_get_hierarchy` reporting
`Bone1`'s id as `"40000000"` matched Cmd History's own log of a real
manual click on that bone exactly. See `PLAN.md` "IK chain
configuration writes" for the full investigation, including a
suggestive (not yet confirmed) link to item 3's unexplained
`SelectItem 40010000`.

**Surface/material writes** - `lw_set_surface(surface, color=, diffuse=,
luminosity=, specularity=, glossiness=, reflection=, transparency=, smoothing=)` is the write
side of `lw_get_surface_info`. It sets the inputs of the surface's shader node,
all in one step, and reports what LightWave holds afterwards.

- A Standard shader has all seven. A Principled BSDF has color, luminosity (its
  Luminous), specularity and transparency; for the rest set its Roughness or
  Metallic with `lw_set_node_input`. `lw_get_surface_info` doesn't show a
  Principled shader's Luminous, so check that with `lw_get_node_values`.
- An animated input is refused, and nothing is changed.
- `smoothing` is not part of the shader, so any surface has it. It is an angle in
  degrees: polygons meeting at less than that are shaded as one curve. 89.5 suits
  round shapes, 40 keeps a cylinder's rims sharp, 0 gives facets.
  `lw_get_surface_info` reads it in degrees too. Needs the current `lw_mcp_ring.py`.
- The change is in the scene until `lw_save_object` writes the object file.

**Light/object visibility linking** (ROADMAP2.md item 1) -
`lw_include_light(light, obj)`, `lw_exclude_light(light, obj)`,
`lw_include_object_light(obj, light)`, `lw_exclude_object_light(obj,
light)` - wraps `IncludeObject`/`ExcludeObject`/`IncludeLight`/
`ExcludeLight`, controlling which objects a light illuminates (Light
Properties → Objects tab / Item Properties → Lights tab - the same
underlying data either way, confirmed to stay in sync from both
sides). Same numeric-ID fix as the item-relationship tools above.
Confirmed live end to end via the actual UI panels, not just Cmd
History: adding, and toggling Include ↔ Exclude, both correctly
updated the same list entry rather than creating duplicates.

**Per-object render-visibility flags** (ROADMAP3.md item 5) -
`lw_toggle_object_visibility(item, flag)` (`flag` is one of
`"unseen_by_rays"`, `"unseen_by_camera"`, `"unseen_by_radiosity"`,
`"unaffected_by_fog"`) and `lw_set_alpha_channel_mode(item, mode)`.
Different from the light/object illumination linking above -
this is about whether an object is visible to the camera, reflection/
refraction rays, radiosity, or fog at all, not which light illuminates
it. The four toggle flags confirmed live to be real argument-less
toggles (Cmd History logged each bare after clicking the real Object
Properties > Render buttons) - no way to read them back, so the tool
flips rather than sets, same limitation as the Light/IK toggles.
`UnseenByAlphaChannel` turned out to be a real find: it's wrapped bare
in the stub like its four siblings, but Cmd History showed it actually
takes an argument (a real missing-`*args` bug, same class as
`Ring`/`SetRenderDisplay`/`MotionBlur`, fixed here) - and despite its
name, it isn't a boolean at all, it's the Object Properties "Alpha
Channel" dropdown's underlying enum command (confirmed live: `0` = "Use
Surface Settings", `1` = "Constant Value", the only two options this
install's dropdown offered). Shipped as its own tool rather than folded
into the boolean toggles, where it would have been misleading. A UI
freeze occurred during live testing of these two tools, not clearly
attributable to either (both had already logged cleanly beforehand) -
see `PLAN.md` "Per-object render-visibility flags" for the
writeup.
