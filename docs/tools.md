# Tools, resources, prompts and routes

`?` marks an optional argument. A number given as text (`"3"` instead of `3`) is refused;
`top_k` is at least 1, `days_threshold` at least 0 and `limit` from 1 to 200. Free text has a maximum length: a
note 10,000 characters, `technician_notes` and `performed_action` 1,000, `actions_taken` 20
items of up to 200 characters.

*Effect* says what a tool does to the saved data: `reads` saves nothing, `adds` keeps what was
there, `replaces` overwrites or moves it. The client receives the same information as MCP tool
annotations, so it can be careful only with the changes.

## Diagnostics

| Tool | Effect | What it does |
|---|---|---|
| `list_vehicles(category?)` | reads | Lists vehicles: `diagnostic` (FAIL) or `manufactured` (PASS) |
| `get_diagnostic_details(serial_number)` | reads | Full report with the 16 parameters |
| `get_area_breakdown(serial_number)` | reads | Traffic light of the four areas |
| `check_conformity(serial_number)` | reads | For each parameter, the probability that the true value is GREEN, YELLOW or RED given the measurement uncertainty, on the mean of its readings. Verdict GREEN, YELLOW or RED when 95% sure, otherwise UNCERTAIN; and what the promotion does: pass, measure again, ask the person, or block ([evaluation](conformity-evaluation.md)) |
| `get_vehicle_status(serial_number)` | reads | Short summary |
| `get_fleet_anomalies()` | reads | Vehicles in diagnostic, most severe first: how many parameters and areas are RED or YELLOW |
| `find_similar_cases(serial_number, top_k?)` | reads | Past cases with the same abnormal parameters: cosine similarity on how far each value lies outside its GREEN band ([evaluation](similarity-evaluation.md)). Only cases scoring above 0 |
| `compare_vehicles(serial_a, serial_b)` | reads | Difference between two vehicles, parameter by parameter |
| `get_change_history(serial_number?, limit?)` | reads | Changes saved by the server, newest first (20 if `limit` is not given): when, which tool, values before and after, whether the person confirmed them, which program asked ([format](data.md#change-log)) |

## Repairs

| Tool | Effect | What it does |
|---|---|---|
| `log_intervention(serial_number, primary_area, actions_taken?, outcome?, technician_notes?)` | adds | Records a repair and opens a case for the area. Refused if the area is GREEN |
| `update_diagnostic_parameters(serial_number, area, new_values)` | replaces | After the person confirms them in a form, saves new measurements and computes the traffic light again. Each value must be a number inside the parameter's measurement range, and counters whole numbers; otherwise the request is refused before the form |
| `record_repeat_reading(serial_number, parameter, value)` | adds | After the person confirms it in a form, saves one more reading of a GREEN value that is uncertain, up to 3 in all; the verdict is taken on their mean. The value must be inside the measurement range |
| `confirm_repair_and_promote(serial_number, performed_action?)` | replaces | Moves a vehicle from FAIL to PASS and saves its open cases as resolved. Refused on RED; pauses on a GREEN reading that is not GREEN with 95% probability, to measure it again; on YELLOW, or still uncertain after 3 readings, the client shows the person a confirmation form |
| `generate_repair_report(serial_number, use_sampling?)` | reads | Writes a formal report from a fixed template. With `use_sampling`, the client's language model rewrites it (MCP sampling); if the client cannot, the template report comes back with a note |
| `log_technical_note(title, content, serial_number?)` | adds | Saves a note; a title already used is refused, whatever the case. The title is also the file name: 1–100 letters A-Z or a-z, digits, `-` and `_` |

## Sales and statistics

| Tool | Effect | What it does |
|---|---|---|
| `register_sale(serial_number, customer_name, customer_id, sale_price_eur, dealer, warranty_years?)` | replaces | Sells a PASS vehicle. Refused if already sold. Price above 0 and at most 1,000,000 euros, warranty 0–10 whole years, names 1–100 characters |
| `unsold_vehicles(days_threshold?)` | reads | PASS vehicles not sold, by days since the promotion to PASS (`pass_date`) |
| `sales_summary()` | reads | Sold, unsold, revenue, average price |
| `revenue_by_model()` | reads | Revenue for each model |
| `top_customers(top_k?)` | reads | Customers by number of purchases and total spent |
| `fleet_stats()` | reads | Totals, pass rate, average days from inspection to PASS, most common failing area |
| `failure_area_heatmap()` | reads | Number of past failures for each area |
| `avg_time_to_pass(model_filter?)` | reads | Average days from the inspection to the promotion to PASS, for each model |

## Resources

| Address | Content |
|---|---|
| `diagnostics://config/thresholds` | Thresholds of the 16 parameters |
| `diagnostics://config/benchmarks` | Nominal values: the GREEN band of each parameter, by area |
| `diagnostics://vehicles/diagnostic` | Vehicles in diagnostic |
| `diagnostics://vehicles/manufactured` | Vehicles that passed |
| `diagnostics://notes/` | List of notes |
| `diagnostics://notes/{title}` | One note |

## Prompts

`complete_diagnosis(serial_number)`, `report_fleet()`, `vehicle_comparison(serial_a, serial_b)`.

## HTTP routes

| Route | Content |
|---|---|
| `GET /health` | State, version, whether authentication is on |
| `GET /auth-status` | Whether authentication is on |
| `GET`, `POST /oauth/consent` | Consent page: shows the form and checks the password. After 5 wrong passwords the request is cancelled; after 10 within 15 minutes, every password is refused for 15 minutes |
