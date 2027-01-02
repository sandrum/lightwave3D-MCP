# Roadmap 4: what's left (draft)

ROADMAP.md, ROADMAP2.md and ROADMAP3.md are all done, apart from the open
items listed below. This roadmap is the full picture of everything left.
It's built from a pass over every command in
`lwcommandport/layout/__init__.py` (822 Layout commands: 823 method
definitions, with `OBJParts` defined twice) and
`lwcommandport/modeler/__init__.py` (62 Modeler commands).

Coverage, recounted 2026-12-23:

| | Layout commands |
|---|---|
| Sent by a tool | 432 |
| Named in the docs, but no tool sends it | 152 |
| Neither | 238 |

How it was counted: a command counts as sent only if `server.py` or the
ring actually sends it (a literal name, `lw.Name`, or one of the names the
motion-option tools build from a channel letter, such as `XController`).
Docstring mentions don't count. "Named in the docs" is a backticked name in
PLAN.md, ROADMAP.md to ROADMAP3.md or USAGE.md, or a mention in `server.py`.
The first version of this table (162 / 45 / 616) counted any mention in
`server.py` as wrapped, so it overstated that row by about 20.

Of the 238, 194 are views and viewport display, mouse tools, panels and
session commands (see "Not worth wrapping"). The other 44 are:

- **Motion, paths and coordinates:** `*Follow` and `*Transform` for Y, Z,
  H, P, B, SX, SY, SZ; the `Record*` limits;
  `LockAxis`,
  `AutoKeyFixedFrame`, `CopyToPerspective`, and
  `Local`/`Parent`/`WorldCoordinateSystem`.
- **Lights:** `LightLoadNodes`, `LightSaveNodes`, `LightBufferGroup`,
  `SelectLightBufferGroupMembers`, `CustomLight`.
- **Other:** `SaveOptionsEnabled`, `OBJImportScale`, `PlayAudio`,
  `PlayForward`, `PlayBackward`, `NavigationActivateMKB`,
  `NavigationDeactivateMKB`, `RecentScenes`, `SaveCommandList`,
  `SaveCommandMessages`, `SaveLWSC3`, `SaveLWSC4` (aliases of commands
  already wrapped).

Every command can already be sent through `lw_run_command`. What a
dedicated tool adds is a confirmed argument format, a read-back where
the SDK has one, and refusal of inputs that pop modal dialogs. The
stub's signatures have been wrong often enough (`MotionBlur`,
`NoiseFilter`, the `ColorSpace*` family) that each one still needs a
Cmd History check.

## How each item gets done

- **One branch per category.** Start from an up-to-date `main`, and
  fast-forward the branch into `main` once the work is live-verified
  and CI passes.
- **Unit tests for every new tool** in `tests/unit/`, run against the
  stand-ins (`fake_layout`, `fake_query`, `tests/fake_lwsdk.py`). They
  test the tool's own logic: argument mapping, label translation,
  refusals that send nothing, and read-back parsing.
- **Existing tests keep passing unchanged.** If a change seems to need
  an old test edited, that means the old behaviour changed, so it gets
  flagged rather than quietly adjusted.
- **Live check in Layout before merging**, with Cmd History as the
  reference for argument formats.

## Open items carried over

- **Dynamics**: Bullet is done (`lw_set_dynamics_body`, `lw_get_dynamics`,
  `lw_set_dynamics`, `lw_set_dynamics_world`, `lw_reset_dynamics`, PLAN.md
  "Dynamics"), `lw_set_constraint_bodies` and `lw_bake_dynamics`. FX: cloth,
  collision and gravity are done (`lw_calculate_fx`, `lw_get_fx_settings`,
  `lw_set_fx_settings`, PLAN.md "FX plug-ins"), and snapshots show the
  shapes (PLAN.md "FX shapes in snapshots") and the particles
  (`lw_get_particles`, PLAN.md "Particles in snapshots") and items on them (PLAN.md
  "Hard bodies and FX_Link in snapshots"). SoftFX, HardFX, wind and particles
  have named settings too (PLAN.md "Settings of the other FX plug-ins").
- **Gap**: a surface's smoothing can't be set. The only call for it crashes
  Layout (PLAN.md "lw_set_surface without the crash").
- **#4 UI freeze**: only worth chasing if it happens again.
- **`RenderMode(renderintegrator)`**: nothing in the UI to check it against.
- **Reconstruction filter**: read-only. It's a per-buffer setting that
  logs no command.
- **`CreateContentPath`/`RecentContentDirs`**: they look like one-shot
  UI actions, so they're left unwrapped.
- **Modeler reads**: paused. Reading saved `.lwo` files from disk is the
  known substitute.

## Untouched Layout commands, by category

Ranked roughly by how much they'd add.

### 1. Render output - high value (core done)
Done: `lw_get_render_outputs` / `lw_set_render_output` set where a
buffer's render is saved (path, filename, format, save flag), and
`lw_render_scene(auto_frame_advance=)` makes the files land. The old
`SaveRGB`/`SaveAlpha`/`SaveAnimation` commands below did nothing in
2019 and were replaced by the SDK's buffer set; see PLAN.md "Render
output". Multi-Layer output, unpremultiply alpha and custom buffers have
their own tools (PLAN.md "Render saving"). Not working: the old
`SaveRGB`/`SaveAlpha` commands and animation output.
`RenderSelected` is wrapped as `lw_render_selected`, and `lw_snapshot(only=)` gives
its picture without a window (PLAN.md "Rendering selected objects"). Presets and
buffer sets are done too: `lw_save_render_settings`, `lw_load_render_settings`,
`lw_save_render_preset`, `lw_get_render_presets` (PLAN.md "Render settings files,
presets and buffer sets"). `SaveBufferSetPreset` always asks in a window.
Lets a render actually land in a file of your choosing, which the
render tools don't control yet.
`SaveRGB`, `SaveRGBPrefix`, `SaveRGBServer`, `SaveAlpha`,
`SaveAlphaPrefix`, `SaveAlphaServer`, `SaveAnimation`,
`SaveAnimationName`, `SaveAnimationServer`, `UnPreMultiplyAlpha`,
`MultilayerEnabled`, `MultilayerUseOutputPath`, `MultilayerPath`,
`MultilayerFilename`, `AddCustomBuffer`, `RemoveCustomBuffer`,
`LoadRenderSettings`, `SaveRenderSettings`, `SaveRenderPreset`,
`SaveBufferSet`, `SaveBufferSetPreset`, `LoadBufferSet`,
`SyncBufferSet`, `RenderSelected`, `AutoFrameAdvance`.

### 2. Item management and selection - high value (done)
Done: `lw_add_item`, `lw_clone_item`, `lw_rename_item`,
`lw_set_light_type`, `lw_select`, `lw_delete_item`, `lw_clear_items` (see
PLAN.md "Item creation and naming" and "Selection and deleting"), and
`lw_mirror_item`, `lw_replace_item`, `lw_rename_layer` (PLAN.md "Mirroring,
replacing and layer names"). Dead ends: `Mirror` is an unknown command,
`RenameLayerID` opens a window, and `EnableFromSelection`/
`DisableFromSelection` changed nothing that could be read. Per-item state
(lock, visibility, active, colour, icon scale, expand arrows) is done
(`lw_get_item_state`, `lw_set_item_state`, PLAN.md "Per-item settings").
Basic scene editing that currently needs `lw_run_command` and guesswork.
- Create: `AddCamera`, `AddDistantLight`, `AddSpotlight`,
  `AddLinearLight`, `AddAreaLight`, `Clone`, `Mirror`,
  `ReplaceWithObject`, `ReplaceObjectLayer`, `ReplaceWithNull`.
- Change light type: `DistantLight`, `PointLight`, `Spotlight`,
  `LinearLight`, `AreaLight`, `CustomLight`.
- Rename: `Rename`, `RenameLayer`, `RenameLayerID`.
- Select: `SelectByName`, `SelectByPartialName`, `SelectParent`,
  `SelectChild`, `PreviousSibling`, `NextSibling`, `FirstItem`,
  `LastItem`, `PreviousItem`, `NextItem`, `ClearSelected`,
  `SelectAllObjects`, `SelectAllLights`, `SelectAllCameras`,
  `SelectAllBones`, `EnableFromSelection`, `DisableFromSelection`.
- Delete: `ClearAllObjects`, `ClearAllLights`, `ClearAllCameras`,
  `ClearAllBones`.
- Per-item state: `ItemActive`, `ItemLock`, `ItemUnlock`,
  `ItemVisibility`, `ItemColor`, `ItemShowChildren`,
  `ItemShowChannels`, `ItemIconScale`, `ObjectMeshGroup`.

### 3. Animation and motion - high value (mostly done)
Done: `lw_get_scene_timing`, `lw_go_to_frame`, `lw_set_scene_timing`,
`lw_delete_key`, `lw_set_auto_key`, `lw_offset_item`, `lw_save_motion`,
`lw_load_motion`, and a fix to `lw_set_keyframe` (`CreateKey` takes
seconds); see PLAN.md "Animation and motion" parts 1 and 2. Curve shapes,
TCB settings, tangents, handles and pre/post behaviours are done through the
motion file (`lw_get_curves`, `lw_set_curve`, PLAN.md "Animation curves"), so
`SetTCB` isn't needed. Envelopes on light, camera and object settings are
done (`lw_add_envelope`, `lw_remove_envelope`, `lw_set_envelope_key`,
`lw_delete_envelope_key`, PLAN.md "Envelopes on settings" and "Envelope
channel names"). Fog, radiosity intensity and the dynamic range limits can be
animated too (`lw_set_fog`, `lw_set_scene_values`, PLAN.md "Scene-wide settings")). Surface node inputs
can be animated too (`lw_set_node_envelope`, `lw_remove_node_envelope`, PLAN.md
"Surface node envelopes"). Path alignment and
splines are done (`lw_set_path_alignment`, `lw_set_spline`,
`lw_set_spline_shape`, PLAN.md "Motion path settings"). "Same As Item" is
done (`lw_set_same_as_item`, PLAN.md "Same As Item"). Still open below: the
`*Transform` / `*Follow` per-channel commands. Pivots, per-channel
limits, controllers and stiffness are done (PLAN.md "Per-channel motion options").
- Keys and envelopes: `DeleteKey`, `AutoKey`, `AutoKeyFixedFrame`,
  `SetTCB`, `AddEnvelope`, `RemoveEnvelope`, `AddRotation`, `AddScale`.
- Transport: `GoToFirstFrame`, `GoToLastFrame`, `PreviousFrame`,
  `NextFrame`, `PreviousKey`, `NextKey`, `FrameStep`.
- Absolute transforms: `PositionItem`, `PositionItemWorld`,
  `RotationItem`, `RotationItemWorld`, `ScaleItem`, `ScaleItemWorld`,
  plus the `*BlendMethod`/`*Blend` variants.
- Pivots: `PivotPosition`, `PivotRotation`, `RecordPivotRotation`.
- Motion files: `LoadMotion`, `SaveMotion`.
- Paths: `SplineItem`, `ClosedSpline`, `FlipSideSpline`, `SplineFit`,
  `PathAlignLookAhead`, `PathAlignMaxLookSteps`, `PathAlignReliableDist`.
- Per-channel limits and IK (9 channels each: X Y Z H P B SX SY SZ):
  `*Controller`, `*Limits`, `Limit*`, `*Stiffness`, `*Transform`,
  `*Follow`, and `RecordMin/MaxPosition/Angles/Scale` - about 60
  commands, all one pattern. DONE except `*Transform` and `*Follow` (no
  effect found) and `Record*` (side effects): `lw_get_motion_options`,
  `lw_set_channel_limits`, `lw_set_channel_controller`,
  `lw_set_channel_stiffness`, `lw_set_pivot`.
- Scene timing: `FramesPerSecond`, `FractionalFrames`,
  `DefaultSceneLength`, `DefaultStartFrame`, `ParentInPlace`.

### 4. Object properties - medium-high (mostly done)
Done: `lw_get_object_properties`, `lw_set_object_properties`,
`lw_set_object_flag` (PLAN.md "Object properties"). Not done: the
bump/displacement/subdivision order commands, `PolygonSize` and
`ShadeEdges` (no readable effect), `AddPartigon`, `CalculateAllNormals`,
`RenderLines`, `RenderInstances`; the morph toggles need a morph amount;
`SubPatchUV` doesn't exist in 2019.1.5. Original list:
`SubPatchLevel`, `SubdivisionOrder`, `SubPatchUV`, `MatteObject`,
`MatteColor`, `ObjectDissolve`, `DistanceDissolve`,
`MaxDissolveDistance`, `CastShadow`, `ReceiveShadow`, `SelfShadow`,
`ShadowOffset`, `BumpDisplacement`, `BumpDisplacementDistance`,
`BumpDisplacementOrder`, `DisplacementMapOrder`, `PolygonSize`,
`ParticleThickness`, `LineThickness`, `FogLevel`, `PolygonEdgeFlags`,
`PolygonEdgeThickness`, `PolygonEdgeColor`, `PolygonEdgeZScale`,
`ShadeEdges`, `ShrinkEdgesWithDistance`, `ShrinkEdgesNominalDistance`,
`MorphSurfaces`, `MorphMTSE`, `MetaballResolution`, `AddPartigon`,
`CalculateAllNormals`, `RenderLines`, `RenderInstances`.

### 5. Light properties - medium-high (mostly done)
Done: `lw_get_light_properties`, `lw_set_light_properties`,
`lw_set_light_flag` (PLAN.md "Light properties"), light nodes through the node
tools and `lw_set_light_projection` (PLAN.md "Light nodes and projected
pictures"). Not done: the buffer-group commands, `SaveLight`; the shadow map and
`LightSamples` commands have no readable effect, and
`DoubleSidedAreaLights`/`AffectCaustics` don't exist in 2019.1.5.
Original list:
- Shadows: `ShadowType`, `ShadowColor`, `ShadowMapSize`,
  `ShadowMapFuzziness`, `ShadowMapFitCone`, `ShadowMapAngle`,
  `CacheShadowMap`, `ShadowExclusion`.
- Other: `AffectDiffuse`, `AffectSpecular`, `AffectOpenGL`,
  `LightEdgeAngle`, `ProjectionImage`, `VolumetricLighting`,
  `DoubleSidedAreaLights`, `LightBufferGroup`,
  `SelectLightBufferGroupMembers`, `SaveLight`.
- Light nodes: `LightUseNodes`, `LightLoadNodes`, `LightSaveNodes`. DONE.
- Lens flares: DONE (`lw_get_lens_flare`, `lw_set_lens_flare`,
  `lw_set_lens_flare_element`, `lw_set_global_lens_flares`; `LensFlare` is
  `lw_set_light_flag`). Not wrapped: `FlareOptions` (opens the panel). See
  PLAN.md "Lens flares".

### 6. Camera properties - medium (mostly done)
Done: `lw_get_camera_properties`, `lw_set_camera_properties`,
`lw_set_camera_flag` (PLAN.md "Camera properties"). Not done:
`NoiseSampler`, `EnhancedAA`, `SoftFilter` (no readable effect).
Original list:
`FocalDistance`, `DiaphragmSides`, `DiaphragmRotation`,
`ResolutionPreset`, `ResolutionMultiplier`, `PixelAspect`,
`FilmHeight`, `OverscanMode`, `OverscanSize`, `LimitedRegion`,
`RegionPosition`, `FieldRendering`, `MotionBlurSubFrames`,
`MotionBlurPasses`, `ParticleBlur`, `BlurLength`, `NoiseSampler`,
`EnhancedAA`, `SoftFilter`, `Stereoscopic`, `EyeSeparation`,
`UseConvergencePoint`, `ConvergencePoint`, `ConvergenceToeIn`.

### 7. Global render settings - medium (mostly done)
Done: `lw_get_render_globals`, `lw_set_global_render_settings`,
`lw_set_render_flag` (PLAN.md "Global render settings"). Not done:
`ImageProcessing` (not tried), and the commands with no readable effect
(`AmbientOcclusion*`, `CacheRadiosity`, `DitherIntensity`,
`DefaultDitherIntensity`, `HDRFilter`, `EnableMipMapping`,
`UseBackgroundColor`, `BackgroundColor`).
Original list:
`RayTraceTransparency`, `RayTraceOcclusion`, `RayCutoff`,
`LightSamples`, `AmbientOcclusionShadows`, `AmbientOcclusionRange`,
`UseZMinimumMaximum`, `ZBufferMinimum`, `ZBufferMaximum`,
`DepthBufferAA`, `LimitDynamicRange`, `LimitDynamicRangeMin`,
`LimitDynamicRangeMax`, `DefaultDitherIntensity`, `DitherIntensity`,
`HDRFilter`, `CacheRadiosity`, `EnableMipMapping`, `PixelFiltersMT`,
`ImageProcessing`, `UseBackgroundColor`, `BackgroundColor`,
`GroundSqueezeColor`.

### 8. Scene and object file I/O - medium (mostly done)
Done: `lw_save_scene_copy`, `lw_save_scene_legacy`, `lw_save_scene`,
`lw_revert_scene`, `lw_export_object`, `lw_set_obj_export_scale`,
`lw_toggle_obj_export_option` (PLAN.md "Scene and object file I/O"). Not
done: `LoadFromScene` (interactive; `lw_load_from_scene` uses
`LoadElementsFromScene` instead, PLAN.md "Loading items from another scene"),
`SaveAllObjects` (dangerous dialog), `SaveFrozenLwo`/`SaveFrozenWavefrontObj`
(empty output) and `OBJOptions` (not tried). `LoadAudio`/`ClearAudio` are done:
`lw_load_audio`, `lw_get_audio`, `lw_clear_audio` (PLAN.md "Sound on the timeline").
Original list:
`SaveSceneCopy`, `RevertScene`, `LoadFromScene`,
`LoadElementsFromScene`, `SaveAllObjects`, `SaveObjectCopy`,
`ExportLWO2`, `SaveFrozenLwo`, `SaveTransformed`, `SaveWavefrontObj`,
`SaveTransformedWavefrontObj`, `SaveFrozenWavefrontObj`, the `OBJ*`
export options (13), the old-format `SaveLWSC*` variants (9),
`LoadAudio`, `ClearAudio`.

### 9. Plug-ins and servers - medium, riskier (mostly done)
Done: `lw_get_item_plugins`, `lw_list_plugins`, `lw_apply_plugin`,
`lw_remove_plugin`, `lw_set_plugin_enabled`, `lw_reorder_plugin`,
`lw_set_plugin_description`, `lw_activate_master`, `lw_remove_master`,
`lw_add_plugins`, `lw_flush_unused_plugins` (PLAN.md "Plug-ins and
servers"). Not done: `EditServer` (opens a panel), `Generics` (not tried),
`SaveServerDataByItemID`/`LoadServerDataByItemID` (no file written).
Plug-in settings: `lw_get_plugin_settings` reads a block from a scene copy and
`lw_set_plugin_settings` writes it by reloading the edited copy (PLAN.md "Plug-in settings").
Original list:
This is the way into displacement/motion modifiers, image filters,
pixel filters and probably the dynamics plug-ins. Plug-in UIs can pop
dialogs, so it needs careful staging.
`ApplyServerByItemID`, `RemoveServer`, `RemoveServerByItemID`,
`EditServer`, `EnableServer`, `EnableServerByItemID`,
`PositionServerByItemID`, `ReorderServerByItemID`,
`SaveServerDataByItemID`, `LoadServerDataByItemID`,
`SetServerDescriptionByItemID`, `AddPlugins`, `ActivateMaster`,
`ActivateMasterUnique`, `RemoveMaster`, `FlushUnusedPlugins`, `Generics`.

### 10. Compositing images - medium
Done: `lw_get_images`, `lw_get_compositing`, `lw_load_image`, `lw_set_compositing_image`,
`lw_set_foreground_options` (key, clip colors, dissolve, fader alpha), `lw_sync_background_image`,
`lw_remove_image` (PLAN.md "Compositing images"). Not done: `ChangeClipType` (needs an
LWImageID; nothing changed with names or indexes).
Original list:
`SetBackgroundImage`, `SetForegroundImage`, `SetForegroundAlphaImage`,
`SyncImageToFrame`, `EnableForegroundFaderAlpha`,
`SetForegroundDissolve`, `EnableForegroundKey`, `SetLowClipColor`,
`SetHighClipColor`, `ChangeClipType`, `LoadClip`.

### 11. Bones extras - medium-low
Done: `lw_get_bones` (LWBoneInfo read), `lw_add_bone` (AddBone/AddChildBone/AddJoint/AddChildJoint),
`lw_set_bone_flag`, `lw_set_limited_bones`, `lw_set_bone_source`, `lw_set_bone_draw_as_joint`
(PLAN.md "Bones extras"). Not wrapped: `SkelegonsToBones` (needs skelegons), `AddBoneRestLength`
and `BoneNormalization` (no effect seen), `FasterBones` (covered by `lw_set_bone_mode`).
Original list:
`SkelegonsToBones`, `BoneSource`, `AddJoint`, `AddChildJoint`,
`FasterBones`, `NumLimitedBones`, `BoneNormalization`,
`AddBoneRestLength`, `BoneMayaStyleDraw`.

### 12. Dialog handling - DONE
`lw_set_dialog_handling` wraps `AlertLevel` (error alerts become a
status-bar message at Low)
and `AutoConfirm` (answers confirmation questions, Yes). Both confirmed
live; see PLAN.md "Dialog handling". Open: re-test the refusals that
exist to avoid dialogs (Image Cache, GPU noise filter) with these on.

### 13. Previews - DONE (range only)
`PreviewFirstFrame`, `PreviewLastFrame`, `PreviewFrameStep` are wrapped
(`lw_get_preview_range`, `lw_set_preview_range`). The rest cannot run
unattended or has no effect: `MakePreview` needs a click on OK and later on End
Preview, `PlayPreview` opens a Yes/No dialog when nothing is in memory,
`LoadPreview`, `SavePreview` and `PreviewOptions` depend on a panel,
`FreePreview`, `PreviewFrameRateScale` and `PreviewScaleLevel` showed no
effect. See PLAN.md "Previews".

### 14. Preferences - DONE (six settings)
DONE: `AutoSaveObj`, `AutoSaveScene`, `ImageCacheMaximum`, `ImageCacheEnable`,
`MTMeshEval`, `ProtectLegacyScenes` (`lw_get_preferences`, `lw_set_preference`) and
`SaveConfig` (`lw_save_config`, and the reader behind the other two). Showed no
effect: `DefaultKeyframe`, `UseCustomPaths`, `InitialKeyframePerScene`. Not
tried: `LoadConfig` (replaces the live preferences), `ExportSceneInfo` (writes a
file). See PLAN.md "Preferences".
`Undo`/`Redo` are DONE (`lw_undo`, `lw_redo`) but are only a safety net for
moves and keys: 20+ other edit types were tried live and none is recorded, item
adds/deletes are not either, and an undo with nothing left removes the
connector's ring (the tools report `ring_alive`). An Undo after `lw_add_node`
crashed Layout once, so the tools refuse after a surface or node edit unless `force=true`. See PLAN.md "Undo and Redo".

### 15. Instances - DONE (six kinds)
Not in the command list: the built-in instancer has no commands of its own, so the
coverage count missed it. Done: `lw_get_instancers`, `lw_add_instancer`,
`lw_set_instancer`, `lw_remove_instancer` (PLAN.md "Instances"). Not done: the spline and
particle kinds, a target for the copies to face, and node graphs on a source.

### Not worth wrapping
Viewport and display, about 90 commands: views (`TopView`,
`CameraView`...), zoom/fit, grid, `Show*` overlays, OpenGL options,
`Layout_*Viewport`, `ViewPort*`, `BoneXRay` and similar.

Interactive tools, which need a mouse: `MoveTool`, `RotateTool`,
`SizeTool` and the other `*Tool` commands, plus `ChangeTool`, `Reset`,
`Numeric`.

Panels and windows that only open UI: `SceneEditor*`, `GraphEditor`,
`ImageEditor`, `PreviewWindow`, `Presets`, `StudioPanel`,
`EditMenus`, `EditKeys`, `*_SetWindowPos/Size` and others.

Session and account commands, unsafe or pointless: `Quit`, `About`,
`ReportABug`, `RequestAFeature`, `EnterUnlockCode`, `OnLine`,
`OffLine`, `EnableCommandPort`, `DisableCommandPort`, `Model`,
`Synchronize`, the `Studio*` commands, `OpenPCoreConsole`,
`ClosePCoreConsole`, `PCorePython`.

## Modeler

11 of the 62 Modeler commands are used directly. The remaining 51 are
geometry operations, all reachable through `modeler_run_command`:
- Points: `mergepoints`, `weldpoints`, `weldaverage`, `unweld`.
- Polygons: `splitpols`, `mergepols`, `removepols`, `unifypols`,
  `alignpols`, `triple`, `subdivide`, `smooth`, `jitter`, `smscale`,
  `quantize`, `center`.
- Extrude and clone: `pathextrude`, `pathclone`, `railextrude`,
  `railclone`, `skinpols`, `morphpols`, `axisdrill`, `soliddrill`.
- Surfaces and parts: `changesurface`, `changepart`.
- Patches and curves: `make4patch`, `togglepatches`, `toggleccstart`,
  `toggleccend`, `freezecurves`, `smoothcurves`.
- Editing: `cut`, `paste`, `undo`, `redo`, `revert`, `close_all`,
  `sel_invert`, `sel_hide`, `sel_unhide`, `invert_hide`.
- Other: `cmdseq`, `meshedit`, the `setview*` commands, `exit`.

Without Modeler reads, a result can only be checked by saving the
`.lwo` and reading the file. That's on hold with the rest of Modeler.

## Goal: rebuild a picture from your own models

Asked for on Jan 1 2027, started the same day. The user shows an image, names the models to use, and the
server helps rebuild it in Layout. It should be as capable as possible and still general: any
subject (a room, a vehicle, a character, a landscape), any models and any texture naming. Nothing
in a tool may assume one character, one folder or one look; what differs goes in as an argument.

It goes in stages, each ending with a snapshot next to the image:

1. **Know the models.** A catalog for a folder: a picture, size, facing, layers, surfaces, UV maps
   and missing textures of each object, without touching the open scene.
2. **Block it out.** Camera and placement first. One image does not give the lens or the true
   distances, so these are estimates to correct by comparing.
3. **Light it.** Light directions, colors, shadow softness, backdrop.
4. **Refine.** Materials, poses, motion and effects.
5. **Compare.** After every stage; the user says what is still off.

Tools it needs, in order:

- [x] **Compare**: `lw_compare_image` shows the image and a snapshot side by side, blended and as
      outlines, same size, with numbers (PLAN.md "Comparing with a picture").
- [x] **Model catalog**: `lw_catalog_objects`, `lw_find_in_catalog` and `lw_note_in_catalog`, for a
      folder (PLAN.md "Model catalog"). Not yet: whole models put together by a scene file.
- [ ] **Material from texture maps**: from a folder or a list of maps, with naming the caller can
      set, several UV tiles, and a choice of shader node. Color, roughness, metallic, normal and
      opacity. It must say which maps it used, left out (all black) or could not find.
- [ ] **NormalMap picture**: `lw_get_node_values` reads a NormalMap node, but its picture can only be
      set through the graph's text.
- [ ] **Place by view**: put an object at a spot in the camera's picture, at a given distance or
      standing on the ground, and fit the camera around chosen items over a frame range.
- [ ] **Soft hair and cloth**: the recipes in PLAN.md as a tool for any strands and any body.

Seen once on Jan 1 2027, cause unknown: Layout crashed in `SaveObjectCopy` (`lw_export_object`) right
after NormalMap nodes were added to two surfaces of a 62 MB object. Look into it first, as the
snapshot tools save objects the same way.

Start with a small trial: an image with one to three objects, clear lighting and no posed
character. What it turns out to lack decides the order of the rest.

## Suggested order

The first pass is done: render output, dialog handling, item management,
animation, object, light and camera properties, and plug-ins.

Values of simple nodes (Color, Scalar, Image, Gradient, textures) are done, see
PLAN.md "Values of simple nodes".

Render presets and buffer sets are done (category 1).

Scene-wide settings are done as far as LightWave allows: the backdrop colours
cannot be animated. Modeler stays paused.

"Goal: rebuild a picture from your own models" is on hold since Jan 1 2027. A first try posed a
rigged mech from a picture, camera included; the solver is not a tool yet.

Next: **Material from texture maps** (in that list, but useful by itself).
