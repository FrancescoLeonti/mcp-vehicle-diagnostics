# Data

All the data comes from `scripts/generate_dataset.py`. Everything is invented.

| Folder in `data/seed/` | Content |
|---|---|
| `diagnostic/{Model}_{Serial}/` | 10 vehicles in diagnostic: 8 with a fault, 1 all GREEN, 1 YELLOW |
| `manufactured/{Model}_{Serial}/` | 20 vehicles that passed, 16 of them sold |
| `interventions/{Serial}_{area}_history.json` | 16 resolved cases |

- **Serial number:** 3 letters, 3 digits, 2 letters, for example `YLW002BB`.
- **VIN:** starts with `RIQ`. Real VINs never use the letters I, O and Q.
- **`inspection_date`:** the day of the inspection.
- **`pass_date`:** the day the vehicle was promoted to PASS; only in `manufactured/`. A vehicle
  with no fault passes on the day of its inspection.
- **Resolved case:** one repaired area of a vehicle that passed. `log_intervention` opens a
  case in the vehicle's report (`open_cases`), keeping the parameters measured at that moment;
  `confirm_repair_and_promote` closes it and writes it to `interventions/`. Only resolved cases
  (`outcome` PASS) are used by `find_similar_cases` and `failure_area_heatmap`.
- **`repeat_readings`:** further readings of a GREEN value that was uncertain, recorded by
  `record_repeat_reading`; absent when there are none. The stored value stays the first
  reading; the promotion and `check_conformity` decide on the mean. A new value after a
  repair clears them.

## Change log

`data/work/changes.jsonl` has one line for every change the server saved; nothing removes a line
except `--reset-data`, which starts the whole working copy again. A request that was refused, or
not confirmed, leaves no line.

| Field | Content |
|---|---|
| `time` | When it was saved, with the time zone |
| `tool`, `serial_number` | What was called, on which vehicle (`null` for a note about no vehicle) |
| `before`, `after` | The values replaced and the new ones; `before` is `null` when something was only added |
| `confirmed_by_person` | `true` if the person confirmed it in a form, `false` if no form was needed |
| `program` | Name and version the client declares. The person is not known |

The line is written right after the change. It is missing if the server stops exactly in between, or
if the file cannot be written: then the change stays saved and the line goes to the server's own log.
A line that is not a change, for example edited by hand, is skipped.

A sale is logged with the customer's code and the price, without the name; a note with its title,
without the text; a repair without the technician's notes.

## Thresholds

| Area | Parameter | GREEN | YELLOW range |
|---|---|---|---|
| Powertrain | `engine_compression_bar` | 12.0 – 99 | 10.0 – 99 |
| | `idle_rpm` | 750 – 850 | 700 – 950 |
| | `throttle_response_ms` | 0 – 150 | 0 – 200 |
| | `exhaust_co_ppm` | 0 – 499 | 0 – 700 |
| Electrical | `battery_voltage_v` | 12.4 – 99 | 12.0 – 99 |
| | `battery_soh_pct` | 85 – 100 | 70 – 100 |
| | `alternator_output_v` | 13.8 – 14.4 | 13.4 – 14.8 |
| | `can_bus_error_count` | 0 | 0 – 2 |
| Chassis | `brake_pressure_bar` | 100 – 999 | 85 – 999 |
| | `brake_balance_pct` | 60 – 65 | 55 – 70 |
| | `steering_play_deg` | 0 – 4.99 | 0 – 8 |
| | `suspension_drop_mm` | 0 – 7.99 | 0 – 12 |
| ADAS | `headlight_alignment_mrad` | 0 – 9.99 | 0 – 15 |
| | `abs_response_ms` | 0 – 79 | 0 – 100 |
| | `ecu_fault_codes` | 0 | 0 – 1 |
| | `adas_calibration_score` | 95 – 100 | 85 – 100 |

GREEN is checked first, then YELLOW: the YELLOW range contains the GREEN one, so a value is
YELLOW when it is in the YELLOW range but not in the GREEN one. Every other value is RED.
The bands have no gaps: a value just past a GREEN limit (for example 99.5 bar of brake
pressure) is YELLOW.

## Simulated faults

Each fault moves only the parameters listed here. The cause is saved as `root_cause` in the resolved
cases, never in the reports of the vehicles still in diagnostic.

| Area | Root cause | Parameters affected | Resolved cases |
|---|---|---|---|
| Powertrain | `worn_injectors` | throttle response, CO | 2 |
| | `low_compression` | compression, idle speed | 1 |
| | `egr_fouling` | idle speed, CO | 1 |
| Electrical | `weak_battery` | battery voltage, battery health | 3 |
| | `alternator_failure` | alternator output, battery voltage | 1 |
| | `can_bus_fault` | CAN bus errors | 1 |
| Chassis | `brake_fluid_leak` | brake pressure, brake balance | 2 |
| | `steering_rack_wear` | steering play | 1 |
| | `worn_dampers` | suspension drop, steering play | 1 |
| ADAS | `headlight_misalignment` | headlight alignment | 1 |
| | `abs_sensor_failure` | ABS response, fault codes | 1 |
| | `adas_decalibration` | calibration score | 1 |
