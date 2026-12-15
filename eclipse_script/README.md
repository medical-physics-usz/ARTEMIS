# Eclipse ESAPI Project

This folder contains the full ARTEMIS Eclipse Scripting API project.

The plugin keeps its ESAPI- and WPF-independent logic in a portable `Core/`
folder. That code is compiled into the single plugin DLL and, as linked source,
into a cross-platform test project. This keeps the clinical integration in its
required Windows environment while allowing independent logic to be tested on
any supported development platform.

## Projects and solutions

| Component | Why it exists | How to use it |
| --- | --- | --- |
| `USZ_ARTEMIS/` | This is the main Eclipse plugin. It contains the ESAPI entry point, WPF user interface, and code that communicates with Eclipse. It targets .NET Framework 4.8 and x64 and depends on the proprietary Varian ESAPI assemblies. It builds to a single plugin DLL. | Put ESAPI-, Eclipse-, and WPF-dependent code here, outside `Core/`. Build and test it through `USZ_ARTEMIS.sln` on the licensed Windows workstation. |
| `USZ_ARTEMIS/Core/` | This folder holds logic that does not need ESAPI or WPF, in the `USZ_ARTEMIS.Core.*` namespaces. It is part of the main project, not a separate assembly. The test project compiles the same files, which makes fast offline testing possible without Eclipse. | Put reusable calculations, validation, rules, and other independently testable logic here. Do not use Varian, WPF, or other Windows-only APIs. The code must compile as C# 7.3 on .NET Framework 4.8. List each new file in `USZ_ARTEMIS.csproj`; the test project includes the folder automatically. |
| `USZ_ARTEMIS.Core.Tests/` | This is the xUnit regression-test project for the `Core/` logic. It targets .NET 10 and compiles `USZ_ARTEMIS/Core/` and a few ESAPI-independent plugin helpers as linked source. It has no project reference to the plugin, ESAPI, or WPF. | Add tests here whenever portable behavior changes. Run them with `dotnet test USZ_ARTEMIS.Offline.sln`. These tests complement, but do not replace, Windows builds and Eclipse integration testing. |
| `USZ_ARTEMIS.Offline.sln` | This solution contains only `USZ_ARTEMIS.Core.Tests`. It avoids loading the main plugin and therefore does not require Visual Studio, Windows, or local ESAPI assemblies. | Use this solution for routine cross-platform development and CI of portable logic. From `eclipse_script/`, run `dotnet test USZ_ARTEMIS.Offline.sln`. |
| `USZ_ARTEMIS.sln` | This is the production Visual Studio solution. It contains only `USZ_ARTEMIS`. It excludes the offline test project so the clinical build remains separate from the cross-platform test toolchain. | Open this solution in Visual Studio on Windows to restore packages and build the x64 Eclipse plugin. The authoritative build and all Eclipse integration testing use this solution and the intended ESAPI installation. |

The source sharing is:

```text
USZ_ARTEMIS/Core/**/*.cs --compiled into--> USZ_ARTEMIS plugin DLL
                         --linked into----> USZ_ARTEMIS.Core.Tests
```

There are no project references between `USZ_ARTEMIS` and
`USZ_ARTEMIS.Core.Tests`, and no separate Core assembly to deploy. The C#
namespaces and ESAPI entry point remain stable. The production target is
ESAPI 19.0 / Eclipse 19.0, .NET Framework 4.8, and x64.

## Versioning

The plugin version has a single source: `ArtemisVersion` in
`USZ_ARTEMIS/Version.props`. To bump it, change only that value. The build
derives the DLL name `USZ_ARTEMIS_v<version>.esapi.dll`, the assembly, file,
and informational versions, and the version shown in the Eclipse window title.
The value must have four numeric parts (by convention `YY.M.D.N`), each at most
65534. `PluginVersionSourceTests` in the offline tests fails if the version
literal is copied into another plugin source file.

## Required Local Files

Varian ESAPI assemblies are proprietary and are not committed to Git. For local builds, place them here:

```text
eclipse_script/ESAPI-19.0/
├── VMS.TPS.Common.Model.API.dll
└── VMS.TPS.Common.Model.Types.dll
```

NuGet packages are restored into `eclipse_script/packages/`.
Both ESAPI references are pinned to the supplied assemblies' strong-name
version `1.1.0.24` and are not copied to the output or embedded in the plugin.

Deployment-specific paths are loaded from `USZ_ARTEMIS.esapi.json` beside the
DLL, independent of the versioned DLL filename. Start from
`USZ_ARTEMIS/Configuration/USZ_ARTEMIS.AppPaths.example.json` and keep the local
file out of Git. When `USZ_ARTEMIS.esapi.json` is present under
`Configuration/`, the Visual Studio build copies it beside the output DLL.

The same local JSON file accepts `CouchConfiguration`. Leave it empty only when
the selected Eclipse couch model has a single configuration, as documented in
the ESAPI 19.0 [StructureSet reference](reference/esapi-19/API/StructureSet.md#addcouchstructures).
If the model has multiple configurations, set the exact commissioned configuration
name, preserving the previous rails-in geometry where applicable. ARTEMIS does
not guess a configuration name or retry with another configuration.

ESAPI 19.0 replaces the two `RailPosition` arguments and three HU arguments of
`AddCouchStructures` with a configuration name and an HU-override dictionary.
The supplied reference does not specify the dictionary keys. ARTEMIS therefore
passes an empty dictionary, then assigns and reads back the existing clinical HU
overrides on the returned structures by ID: `CouchSurface = -432` for
`Exact IGRT Couch, medium`; `CouchSurface = -900` and `CouchInterior = -700`
for `Exact_Couch_Top_with_Flat_panel`. Other components retain their Eclipse
model values. Missing or ambiguous override targets and failed assignments
raise errors and trigger removal of the incomplete couch. The existing BODY
restoration and couch repositioning rollback remain in place.
If the initial replacement fails after removing an existing couch, the error
explicitly instructs the user to discard the modifications; that original
couch is not automatically restored by the initial creation path.

## Preprocessing launcher

The **Launch preprocessing** button above **Plan Adaptation** starts the
separately deployed Python executable. Set `PreprocessingExecutablePath` and
`PreprocessingWorkingDirectory` to absolute paths in `USZ_ARTEMIS.esapi.json`
(or the configuration selected by `USZ_ARTEMIS_APP_PATHS`). Use the existing
standalone launcher's `ExecutablePath` and `WorkingDirectory` values when
migrating. Keep `.env` beside the executable, even when the configured working
directory is different.
No Python build or source dependency is added to the ESAPI solution.

The button passes four positional arguments: patient ID, open plan ID, plan
DICOM UID, and Windows username, matching the standalone launcher. The Python
GUI currently consumes the first three arguments. A patient and plan must be
open; incomplete context, missing or invalid configuration, unavailable paths,
process-start failures, and nonzero exit codes produce an error dialog. The
launch is asynchronous and does not save or modify the plan. The standalone
launcher remains available for independent deployment.

Build and deploy the updated main ESAPI plugin. On the licensed Eclipse 19.0
workstation, confirm the button location and launch a commissioned test case;
verify the patient/plan shown in preprocessing and `.env` loading from beside
the executable with a different working directory. Verify paths containing
spaces, missing configuration, unavailable executable/working directory, and
Windows denying process startup. On a test deployment, omit a required `.env`
setting and verify that Eclipse reports the startup failure.
The launch helper is tested offline through linked source.

## Record times

**Record times** (left panel, **Workflow times**) opens a read-only table for
the plans of the open course. It saves nothing. Each delivered fraction is one
row, and a plan without recorded treatment has one row.

| Column | Source |
| --- | --- |
| Planning image, Planning image created | ESAPI `PlanSetup.StructureSet.Image`: `Id`, `CreationDateTime` |
| Structure set modified | ESAPI: latest `HistoryDateTime` of the structure set and its structures |
| Plan created | ESAPI `PlanSetup.CreationDateTime` |
| Plan approved, Treatment approved | ESAPI `PlanSetup.ApprovalHistory`: latest `PlanningApproved` and `TreatmentApproved` entries |
| Fraction, Treatment start, Treatment end | ARIA `TreatmentRecord` and `RadiationHstry`, matched by plan UID |
| CBCT | ESAPI CBCT images (ID starts with `kVCBCT`, or the image type says cone beam): `CreationDateTime` |

Treatment start and end are the earliest start and latest end of the fraction's
treatment deliveries, so an interrupted fraction stays one row. Setup,
verification and open-field portal image records are not counted. A CBCT
belongs to the fraction of the patient's next treatment delivery, in any plan,
as in the CBCT recalculation tools. A CBCT with no recorded treatment after it
is listed above the table. **Copy table** copies tab-separated text for a
spreadsheet. Times are shown as ARIA stores them.

Set `AriaDatabaseSettingsPath` in `USZ_ARTEMIS.esapi.json` to the site's shared
ARIA settings XML, the same file the plan recalculation script uses (`dbserver`,
`dbname`, `approle`, `approlepwd`). ARTEMIS connects with Windows
authentication and read-only intent, then activates the application role. If
the settings or the database are unavailable, the ESAPI columns are still shown
and the treatment columns show `n/a` with the reason.

Validate on the Eclipse 19.0 workstation with commissioned test patients:
compare each column with Eclipse and ARIA (Treatment History, image and plan
properties), including an interrupted fraction, an intrafraction CBCT, a plan
that was unapproved and approved again, and a missing settings file. Confirm
that editing a contour moves **Structure set modified**.

## Plan copying

Plan copying checks whether the destination structure set can use physical
material table `AcurosXB-13.5`, assigns it immediately after copying, and reads
it back. An already assigned matching table is left in place. If the check,
assignment, or verification fails, ARTEMIS shows a warning and continues plan
copying; assign or verify the table manually in Eclipse before dose calculation.
This setting belongs to the destination structure set and therefore also affects
other plans sharing it. It does not select the plan's dose-calculation model.
The implementation uses the ESAPI 19.0
[physical material table methods](reference/esapi-19/API/StructureSet.md#canusephysicalmaterialtable).

After copying optimization objectives, an information dialog reminds the planner
to manually enable **Avoid entry dose** for `OR_Hip_Water_Ph` when that structure
is present in the destination structure set, including when it is empty.
For present structures, a separate warning requires manual verification that
`OR_Hip_Water` and `OR_Hip_Water_Ph` have material override **Water**, and
`HighDensity_Ph` has material override **Titanium Alloy**, before optimization
or dose calculation. Absent structures do not produce reminders.

These named material overrides cannot be read through the public ESAPI 19.0
`Structure` API, as checked against the supplied 19.0 assembly and
[Structure reference](reference/esapi-19/API/Structure.md#getassignedhu).
HU overrides and the structure set's physical material table do not confirm
the named material assignment. ARTEMIS therefore requests manual verification
and does not report these overrides as automatically verified or change them.
The reminder logic is tested offline through linked source. Rebuild and deploy
the main ESAPI assembly, then verify
the information and warning dialogs on Eclipse 19.0 with each target structure
present and absent, both Water structure IDs present, an empty target structure,
and correct, missing, or incorrect named material overrides.

## Accela QA and plan adaptation

Choose `Accela1008` under **Treatment Machine** to show **Send to DoseCHECK**
in place of **Send to SciMoCa**. For water recalculation, choose
**sCT QA (DoseCHECK)**; **sCT QA (Eclipse)** is disabled for Accela1008 and
enabled only for Edge2018 and TrueBeam3232. Calculate and save the adapted plan in Eclipse and
reopen ARTEMIS with that plan active before exporting. ARTEMIS checks the
treatment beams against the selected machine and QA workflow. The DoseCHECK
exporter also requires the saved Eclipse plan ID to match the RT Plan Label in
the DICOM database.

Configure `DoseCheckExecutablePath`, `DoseCheckWorkingDirectory`,
`DoseCheckPsqaExecutablePath`, and `DoseCheckPsqaWorkingDirectory` in the local
JSON. Deploy the executables with their existing environment configuration.
The exporter's console window is shown while it runs; ARTEMIS waits for it to
close, then reports listener acceptance, and the final result is available in
DoseCHECK. Water PSQA sends a derived DICOM set with a `_QW` plan label and
uses the original Eclipse dose grid for comparison. The original label must
leave room for that suffix within the DICOM 16-character limit.

Set `AccelaPlanCopyEnabled` to `true` where the source beam configurations,
Accela retargeting, existing IGRT couch model and configuration, and calculation
model have been commissioned. QA of an existing Accela plan is available
independently of this setting. On Eclipse 19.0, verify setup and treatment beam
geometry, MLC and control-point compatibility, couch placement, and explicit
cleanup or discard instructions on incompatible inputs.

SciMoCa, standard DoseCHECK, and DoseCHECK water PSQA use the same
`FLAG_BLOCK_SCRIPT` on the production SMB share. Drain in-flight exports and
update or roll back the three exporters together, including the paths used by
standalone Eclipse scripts. Validate permissions and lock handoff in separate
Citrix sessions on one host and across hosts before clinical deployment. Use
commissioned test cases to verify the Accela QA actions, including both
DoseCHECK results and the disabled **sCT QA (Eclipse)** button, and exercise the
existing Edge and TrueBeam QA actions.

## MLC opening metrics in plan comparison

**Compare to original plan** reports MLC metrics according to each beam's
treatment unit. Edge and TrueBeam beams report the mean MLC opening (MMO) only.
Accela1008 beams report SAS10, edge penalty, 1-MCS and penumbra ratio, but no
MMO. A section is shown when either plan has a beam that it applies to, so an
Edge or TrueBeam comparison shows only MMO and an Accela comparison omits MMO.
When the two plans are on different families, such as an Accela copy compared
with its Edge original, all sections are shown. Each beam then has values for
its own metrics and `n/a` with the reason for the others.

**Compare to original plan** uses the historical mean MLC opening (MMO)
calculation for treatment beams on non-Accela units. It skips the first leaf
pair at each control point and averages absolute bank-to-bank gaps greater
than 0.01 mm. This also counts crossed pairs whose absolute gap exceeds
0.01 mm. MMO is not calculated for Accela1008 beams. In a mixed comparison an
Accela1008 beam shows `n/a (not for Accela)` as a warning.

**Compare to original plan** reports the Small Aperture Score (SAS10) for
each Accela1008 treatment beam. The score is the percentage of open MLC
apertures with a gap strictly below 10 mm. ARTEMIS pools the observations
across all recorded control points in each beam. Each observation counts
equally and the gap uses the MLC positions before jaw clipping.

Accela1008 beams use a dual-layer, staggered MLC, and ESAPI reports both layers
in one leaf array. ARTEMIS follows the Eclipse NEO definition.
It intersects the layers on strips bounded by both layers' leaf boundaries and
counts a strip as open only when its gap exceeds the 0.5 mm parking gap of
closed leaves. The layer geometry is in `StackedMlcGeometry.Accela`. On a
two-arc VMAT reference plan, this reproduced the Eclipse NEO values of 38.7 % and 39.7 %, while the
per-leaf-pair score gave 48.2 % and 47.5 %. The geometry assumes that the 93
ESAPI leaf columns hold the 46-pair distal layer and then the 47-pair proximal
layer. Because the layers are staggered, swapping the two blocks changes only
the outermost strips.

After the fields, the panel reports a plan SAS10. It pools the open
observations of all treatment beams, so each one counts equally. On the
reference plan this gave 39.2 %, matching Eclipse NEO. The mean of the field
scores and the MU-weighted mean also rounded to 39.2 %, so that plan does not
show which aggregation Eclipse uses. If any beam has no MLC, no control points
or invalid leaf positions, the plan score is `n/a` with that reason. A plan with
a beam on another treatment unit shows `n/a (Accela only)`.

Below SAS10, the panel reports three MLC complexity metrics for Accela1008
beams, each in its own section. They follow the Eclipse NEO definitions in
`reference/eclipse_algorithms/` and use the same layer intersection and
0.5 mm open threshold as SAS10:

- **Edge penalty** (1/mm, Younge et al. 2012) sums perimeter over area for
  each separate aperture of a control point. Adjacent open strips belong to the
  same aperture only when their leaf intervals overlap. The perimeter counts
  the leaf-side edges, so the tip edges are left out.
- **1-MCS** (McNiven et al. 2010) is one minus the product of the leaf
  sequence variability of both banks and the aperture area variability. The
  aperture area variability is relative to the largest opening of each strip
  over the field.
- **Penumbra ratio** (%) is the area within 2.8 mm of the leaf tips and within
  2.3 mm of exposed leaf sides, divided by the aperture area. Overlapping bands
  are counted once.

Each control point is weighted by half of the meterset segment on either side,
as in the Eclipse NEO guide. The field value is the weighted mean over control
points with an open aperture. The plan value is the MU-weighted mean of the
field values. In a mixed comparison, beams on other treatment units show
`n/a (Accela only)`.

On the two-arc reference plan, 13 of the 15 displayed values matched Eclipse
NEO. Two differ by one unit in the last digit. Field 1 edge penalty is 0.391
1/mm against 0.392 (unrounded 0.3906). The plan penumbra ratio is 50.2 %
against 50.3 % (unrounded 50.23 %). The plan edge penalty and 1-MCS confirm the
MU-weighted plan rule. The cause of these two differences is not known, and
they do not depend on the ESAPI layer order.

The QA panel lists fields in beam-number order of the selected plan, followed by
reference-only fields in their own beam-number order. It matches treatment beams by exact ID for all metrics. MMO
shows the relative percentage change. SAS10 shows the difference in percentage
points, as does penumbra ratio. Edge penalty and 1-MCS show the absolute
difference. Valid comparisons use informational styling. Missing, ambiguous,
or invalid beam data produces an `n/a` warning with the reason while retaining
an available score from the other plan.

SAS10 and the complexity metrics use the Core calculators compiled into the plugin. After rebuilding and
deploying the main plugin, verify a field with hand-counted leaf gaps, including
a 10 mm gap, and representative IMRT and VMAT comparisons in Eclipse 19.0.
Exercise reordered and unmatched beam IDs in both metrics, including a manually
selected base plan with fewer treatment beams. Also exercise a beam without an
MLC. Verify MMO with a hand-counted field that has an opening in the first
leaf pair and a crossed pair after it. For Accela, compare SAS10, edge penalty,
1-MCS and penumbra ratio with Eclipse NEO on the commissioned reference plan. A mismatch means the ESAPI leaf columns are
not laid out as two consecutive layer blocks. Confirm that an all-Accela
comparison shows no MMO section, that Edge and TrueBeam comparisons show only
MMO, and that an Accela copy compared with its original shows all sections.

## Build

Open `USZ_ARTEMIS.sln` in Visual Studio on Windows. Restore NuGet packages and
build the x64 configuration. Build outputs are generated under the main
project's `plugins/` folder and are ignored by Git.

```powershell
MSBuild.exe USZ_ARTEMIS.sln /restore /p:RestorePackagesConfig=true /p:Configuration=Release /p:Platform=x64
```

The migration audit also checked every other modified or removed member listed
in the ESAPI 19.0 [breaking changes](reference/esapi-19/guide/02-eclipse-scripting-api.md#breaking-changes-in-esapi-190).
None has an active call site in this project. The exact couch signature was
verified against the supplied 19.0 API DLL as well as the member reference.

Before clinical deployment, validate on the licensed Eclipse 19.0 workstation:

- Configure and verify the selected couch configuration, component IDs, rail
  positions, HU assignments, image orientation, and automatic positioning.
- Check BODY restoration, retry success, and rollback after creation or HU
  assignment failures. If cleanup or restoration fails, discard the changes.
- Exercise plan copying, structure creation and metadata rules, clinical-goal
  evaluation, and QA/reporting against commissioned test cases.
- Exercise **Compare to original plan** with exact and shortened ID matches.
  Confirm each compares automatically. Use an unmatched ID in a course with
  several plans and verify the picker offers only the other plans in that
  course. Select a base plan and check its ID in the report. Repeat and cancel,
  including by closing the picker, and confirm the report area clears. With
  only one plan in the course, confirm the action explains that there are no
  other plans to compare.
- Verify automatic material table assignment, an already matching table, and
  warning-only continuation when the table is unavailable or assignment fails.
  Confirm `AcurosXB-13.5` is commissioned for the intended workflow and that
  other plans sharing the destination structure set are accounted for.
- Deploy the rebuilt plugin, remove any `USZ_ARTEMIS.Core.dll` left by earlier
  builds, restart Eclipse, and confirm the displayed version.

## Offline development on macOS

Pure logic lives in `USZ_ARTEMIS/Core/`. The plugin compiles it as part of its
own .NET Framework 4.8 build. The cross-platform tests target .NET 10, compile
the same source files, and are kept in a separate solution that does not load
WPF or ESAPI:

```bash
dotnet test USZ_ARTEMIS.Offline.sln
```

The test project includes every file under `USZ_ARTEMIS/Core/`. It also links a
few ESAPI-independent files from elsewhere in the plugin, such as
`CouchDataExtractor.cs` for the couch HU tests and the launch helpers. Using any
ESAPI or WPF type in these files breaks the offline build.

The offline build uses a newer C# compiler and runtime than the plugin, which
compiles as C# 7.3 on .NET Framework 4.8. It also reports no nullable warnings,
because the shared code is not written for nullable analysis. A newer language
feature or API in `Core/` therefore passes offline and fails only in the
Windows build.

Keep Varian and WPF-dependent code in `USZ_ARTEMIS` outside `Core/`. Its
authoritative build and all Eclipse integration testing remain Windows-only.
