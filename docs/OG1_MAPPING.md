# OG1.0 export — spec notes and variable mapping

Goal: produce an [OceanGliders OG1.0](https://oceangliderscommunity.github.io/OG-format-user-manual/OG_Format.html)
file for a finished deployment **from the files the pipeline already writes**, without changing
gncutils / rugliderqc / existing stages. Status: **planning — nothing implemented yet** (2026-12-08).

Sources: the current OG1.0 manual (page dated 2026-11-06), the NERC NVS OG1 / L05 collections,
and `phase.md` in the OG-format-user-manual repo. Our side was checked against
`uvi_02-20260429T1420` (QC'd profile files in `deployments/2026/<dep>/data/out/nc/sci-profile/delayed/`
and `gncutils_slocum_nc_output/<dep>/trajectory_science/`). Items marked **(unverified)** were not
confirmed verbatim on an NVS page — check before coding.

## How OG1.0 differs structurally

| | Ours (IOOS Glider DAC style) | OG1.0 |
|---|---|---|
| Granularity | one NetCDF per profile (+ trajectory files) | **one file per mission**, `<id>.nc`, id = `<platform_serial>_<start YYYYmmddTHHMMss>_<data_mode>` e.g. `unit_1032_20230512T001245_D` |
| Dimension | `time` | single unlimited `N_MEASUREMENTS` = unique timestamps |
| featureType | `TrajectoryProfile` | `trajectory`; `TRAJECTORY` var with `cf_role = trajectory_id` |
| Conventions | CF-1.6 / ACDD-1.3 | `CF-1.10, ACDD-1.3, OG-1.0`; NetCDF-3 not allowed |
| Names | lowercase (`temperature`) | UPPERCASE NERC OG1 terms (`TEMP`, `CNDC`, `PRES`…) |
| Instruments | `instrument_<x>` | `SENSOR_<L05 type>_<serial>`; every PARAM has `sensor = "SENSOR_…"` |
| QC | QARTOD per test + `<var>_qartod_summary_flag` (1,2,3,4,9) | one `<PARAM>_QC` (byte) per PARAM, IODE flags 0–4 |

## Build approach (no pipeline changes)

1. **Base = QC'd profile files** (`delayed/*.nc`). Only they have salinity/density/oxygen and QC.
   Concatenate, sort by `time`, **drop duplicate timestamps** — consecutive profile files share
   their turnaround points (101 of 200 consecutive pairs in uvi_02-20260429T1420 share 1+ points).
   Skip `qc_queue/*.duplicate|.nosci`.
2. **GPS fixes from `trajectory_science/*.nc`**: `m_gps_lat`/`m_gps_lon` are in Slocum
   **degrees-decimal-minutes** (`DDMM.mmmm`) → convert to decimal degrees; keep only valid fixes
   (`m_gps_status`). Add each fix time as an N_MEASUREMENTS row with `TIME_GPS/LATITUDE_GPS/
   LONGITUDE_GPS` filled and PARAMs at fill (spec doesn't say how GPS rows are filled — inferred).
3. **Metadata** from the deployment's `glider_config_files_json/<glider>/<dep>/science_profile/`
   (`deployment.json`, `global_attributes.json`, `instruments.json`) + a small OG1 config for
   things we don't store today (see Gaps).
4. Validate with IOOS compliance-checker + [`cc-plugin-og`](https://github.com/ioos/cc-plugin-og);
   optionally view with [`glidertest`](https://github.com/OceanGlidersCommunity/glidertest).

## Coordinates

| OG1 | Ours | Notes |
|---|---|---|
| `TIME` (double, s since 1970-01-01T00:00:00Z) | profile `time` | rewrite units string (`+00:00` → `Z`), `calendar = gregorian` |
| `LATITUDE`, `LONGITUDE` (double) | profile `latitude`, `longitude` | ours are interpolated between fixes — fine for these |
| `DEPTH` (double, m, positive down, 0–10000) | profile `depth` (`meters`) | change `standard_name` `sea_water_depth` → `depth` |
| `TIME_GPS`, `LATITUDE_GPS`, `LONGITUDE_GPS` | trajectory `m_gps_*` | DDMM → degrees; fill elsewhere |
| `*_QC` for the above | — | no QC on these today → flag `0` ("no QC applied") |

## Platform / deployment variables

| OG1 | Obligation | Ours | Status |
|---|---|---|---|
| `TRAJECTORY` | mandatory | — | build `<platform_serial>_<start>` |
| `PLATFORM_SERIAL_NUMBER` | mandatory | `deployment.json` `platform.serial_number` → `unit_<n>` | ✓ TWR hull serials (confirmed by user 2026-12-09): uvi_01 = `unit_1108`, uvi_02 = `unit_1107` |
| `WMO_IDENTIFIER` | mandatory | `deployment.json` platform/GA `wmo_id` | ✓ |
| `PLATFORM_MODEL` + `platform_model_vocabulary` (B76) | mandatory | platform `model`, `model_vocabulary` (B7600029) | ✓ |
| `PLATFORM_MAKER` + vocabulary (B75) | suggested | platform `maker`, `maker_vocabulary` | ✓ (pick the B75 URL) |
| `PLATFORM_NAME` | highly desirable | glider name (`uvi_02`) | ✓ |
| `PLATFORM_DEPTH_RATING` (int) | highly desirable | platform `depth_rating` `"1000m"` | ✓ parse → 1000 |
| `GLIDER_FIRMWARE_VERSION` | highly desirable | platform `os_version` / `x_software_ver` | ✓ |
| `DEPLOYMENT_TIME/LATITUDE/LONGITUDE` | mandatory | — | derive from first valid GPS fix |
| `TELECOM_TYPE`, `TRACKING_SYSTEM` | highly desirable | — | constants `iridium`, `gps` |
| `ICES_CODE`, `LANDSTATION_VERSION` | highly desirable | — | GAP (optional) |
| `PROFILE_NUMBER` (int) | highly desirable | profile file order | derive |
| `PROFILE_DIRECTION` (byte: 1 down, −1 up) | highly desirable | — | derive from depth trend per profile |
| `PHASE` (byte) + `PHASE_QC`, `SEGMENT_NUMBER` | highly desirable | — | derive later (surface flag / depth rate); can be phase 2 |

## Sensors (`SENSOR_<type>_<serial>`, attrs from `instruments.json`)

| Ours | OG1 sensor var | `sensor_type_vocabulary` (L05) | Status |
|---|---|---|---|
| `instrument_rbrctd` (RBR Legato3) | `SENSOR_CTD_<serial>` | `L05/current/130` (CTD) | ✓ verified; model L22 TOOL1745, maker L35 MAN0049 already in our JSON |
| `instrument_optode` (Aanderaa 4831) | `SENSOR_DISSOLVED_GAS_SENSORS_<serial>` | `L05/current/351` | ✓ verified (manual's own example) |
| `instrument_dmon` (WHOI DMON) | `SENSOR_HYDROPHONES_<serial>`? | `L05/current/369` **(unverified)** | our DMON has no NVS L22 model term → `sensor_model_vocabulary` (mandatory) GAP |
| `instrument_bb3slo` | `SENSOR_…_9030` | `L05/current/123` optical backscatter **(unverified)** | only uvi_02-20241105T1313 / 20250211T1347 |
| `instrument_adcp` (AD2CP) | `SENSOR_CURRENT_PROFILERS_<serial>` | `L05/current/115` ✓ | only needed if AD2CP variables are exported (not in glider files) |

Attribute map: `long_name`←`long_name`, `sensor_model`←`model`, `sensor_model_vocabulary`←`model_vocabulary`,
`sensor_maker`←`maker`, `sensor_maker_vocabulary`←`maker_vocabulary`, `sensor_serial_number`←`serial_number`,
`sensor_calibration_date`←`calibration_date`. Our `*_vocabulary` fields can hold comma-separated URLs —
pick the single NVS (L22/L35/B75) one.

## Parameters

| OG1 | Ours (profile file) | Our units → OG1 units | sensor | Status |
|---|---|---|---|---|
| `PRES` | `sci_water_pressure` | **bar → dbar (×10)** | CTD | ✓ conversion required (RBR outputs bar) |
| `TEMP` | `temperature` | degrees_C → °C | CTD | ✓ |
| `CNDC` | `conductivity` | **S m-1 → mS cm-1 (×10)** | CTD | ✓ conversion required |
| `PSAL` | `salinity` | 1 → dimensionless | CTD | ✓ |
| `THETA` | `potential_temperature` | °C | CTD | units **(unverified)** |
| `DENSITY` | `density` | kg m-3 | CTD | units **(unverified)** |
| `SOUNDVEL` | `sound_speed` | m s-1 | CTD | units **(unverified)** |
| `DOXY` | `oxygen_concentration` (or `_shifted`) | **µmol L-1 → µmol kg-1** (÷ ρ/1000, using `density`) | optode | **decision: raw or time-shifted** |
| `OXYSAT` | `oxygen_saturation` | percent | optode | units **(unverified)** |
| `TEMPDOXY` | `optode_water_temperature` | °C | optode | ✓ |
| `DPHDOXY` | `sci_oxy4_calphase` | deg | optode | calibrated phase ✓ (by definition) |
| `TPHDOXY` | `sci_oxy4_tcphase` | deg | optode | temp-compensated phase ✓ |
| `BPHDOXY`, `RPHDOXY` | `sci_oxy4_c1rph`, `sci_oxy4_c2rph` | deg | optode | blue / red phase |
| `PITCH`, `ROLL` | `m_pitch`, `m_roll` | **rad → probably degrees (unverified)** | — | |
| `HEADING` | trajectory `m_heading` | rad → degrees? | — | not in profile files |
| `WCUR_X`, `WCUR_Y` | `u`, `v` (depth-averaged current) | m s-1 | — | ✓ term exists ("dead reckoning") |
| `ALTITUDE` | `glider_altitude` | m | — | ✓ |
| — | `water_depth` | — | — | no OG1 term found → drop or keep as non-OG var |
| — | `sci_oxy4_rawtemp/_timestamp/_is_installed`, `sci_m_present_time`, `sci_software_ver`, `m_science_clothesline_lag`, `depth_interpolated`, `*_optimal_shift` | — | — | drop (engineering/intermediate) |

Every PARAM: float, `(N_MEASUREMENTS)`, `long_name`, `units`, `coordinates = "TIME, LONGITUDE, LATITUDE, DEPTH"`,
`sensor`, `standard_name` (where CF has one — ours already carry them), `vocabulary` (`…/collection/OG1/current/<NAME>/`),
`_FillValue`, `ancillary_variables = "<PARAM>_QC"`.

## QC flags

OG1.0: `<PARAM>_QC` byte, `flag_values 0,1,2,3,4` = No QC applied / Good / Probably good / Probably bad / Bad
(IODE_QC, NVS L27). Source: our `<var>_qartod_summary_flag`.

| QARTOD summary | OG1 | |
|---|---|---|
| 1 pass | 1 good | |
| 2 not evaluated | 0 no QC applied | proposed |
| 3 suspect | 3 probably bad | |
| 4 fail | 4 bad | |
| 9 missing | QC fill (value is missing too) | **proposed — spec has no "missing" flag** |
| (no summary flag: THETA, SOUNDVEL, phases, attitude…) | 0 | |

QC'd today: conductivity, temperature, pressure, salinity, density, oxygen_concentration, oxygen_saturation.
`rtqc_method` (global, mandatory): e.g. "Delayed-mode QC with IOOS QARTOD (ioos_qc) via rugliderqc".
The hysteresis tests are separate flags today and not folded into the summary — decide whether to.

## Global attributes

| OG1 | Obligation | Source |
|---|---|---|
| `title`, `platform` (`sub-surface gliders`), `platform_vocabulary` (`L06/current/27`) | mandatory | constants (ours use GCMD → replace) |
| `id`, `start_date`, `date_created`, `featureType`, `Conventions` | mandatory | built (id from `platform.serial_number`) |
| `rtqc_method` | mandatory | constant |
| `contributor_name`, `contributor_role` + `_vocabulary` (W08) | mandatory (PI) | GA `contributor_name/role`; **role → W08 term mapping table needed** |
| `contributor_email` | mandatory (PI) | **GAP — only `creator_email` (Rutgers data team) stored** |
| `contributing_institutions`, `_role` + `_role_vocabulary` (W08) | mandatory (operator) | config: UVI as operator |
| `naming_authority`, `institution`, `program`, `project`, `geospatial_*`, `time_coverage_*` | desirable/suggested | GA (reformat times to `YYYYmmddTHHMMss`) |
| `internal_mission_identifier` | highly desirable | deployment name |
| `contributing_institutions_vocabulary` (EDMO/ROR), `doi`, `data_url`, `end_date` | highly desirable | config / ERDDAP URL |

## Gaps to fill before coding

1. ~~Slocum unit serial numbers~~ — RESOLVED 2026-12-09: `platform.serial_number` in each
   `deployment.json` is the TWR hull serial (uvi_01 = 1108, uvi_02 = 1107) → `unit_1108` / `unit_1107`.
2. **PI contributor email(s)** — DECIDED 2026-12-09: entered manually by the user in the OG1 export
   dialog before each run (not hardcoded). Pre-fill PI name from GA `contributor_name`/`contributor_role`;
   export refuses to run with an empty email. Saved per deployment (DECIDED 2026-12-09) to a NEW
   file `og1.json` (PI name, email, institution) next to that deployment's `deployment.json`;
   rerun pre-fills from it. No `og1.json` yet → suggest values (DECIDED 2026-12-09) from the most
   recent `og1.json` of the same glider, else of any deployment; shown as a visible, editable
   suggestion, and only saved when the user runs the export. GA `creator_email` is the Rutgers data
   team — never use it as the PI email. The export never modifies existing config JSONs, NC files, or
   `pipeline_state.json` — it only reads them and writes `og1.json` + the OG1 output.
3. **Contributor role → NERC W08 term** mapping, and UVI's EDMO or ROR id.
4. **Oxygen**: export raw `oxygen_concentration` or the time-lag-corrected `oxygen_concentration_shifted`
   as `DOXY` (the other could be dropped).
5. **QC**: confirm 2→0 and 9→fill; whether hysteresis flags should affect T/C QC.
6. **DMON**: no NVS model term → `sensor_model_vocabulary` is mandatory; leave DMON out or ask OGDMT.
7. Confirm the **(unverified)** units/terms above against NVS, and read the Slocum example CDL in
   `OG-format-user-manual/og_format_examples_files/` for exact attribute strings.

## Spec inconsistencies noticed (as of 2026-12-08)

- `PHASE` codes: NVS says 0–5, `phase.md` lists 0–7 (all "pending").
- `PROFILE_NUMBER` / `PROFILE_DIRECTION` fill: manual vs NVS disagree.
- `TIME` `_FillValue = -1.0` is below its own `valid_min` (1e9).
- `<PARAM>_QC` `_FillValue = " "` on a byte variable.
- Vocabulary page examples use `agency*` attribute names; the manual table uses `contributing_institutions*` (manual is normative).
- `CYCLE_NUMBER`, `PHASE_SCI` exist in NVS OG1 but not in the manual.
