# Walkthrough

Start from the original data, then connect a client and type the requests in the first column.

```bash
uv run mcp-server -v --reset-data
```

| Request | Expected result |
|---|---|
| Which vehicles in diagnostic have the most severe problems? | `get_fleet_anomalies`: 10 vehicles |
| Where does vehicle WDL553JM have issues? | `get_area_breakdown`: electrical RED, the other areas GREEN |
| Are there past cases similar to WDL553JM? | `find_similar_cases`: a list of cases with a score |
| Compare WDL553JM and LAE448LW | `compare_vehicles`: differences for each parameter |
| Record a repair on the chassis of WDL553JM | Refused: the chassis is GREEN |
| I replaced the battery of WDL553JM, record it | `log_intervention` on the electrical area |
| The battery of WDL553JM now measures 12.6 V and 95% health | `update_diagnostic_parameters`: your client asks you to confirm the values, then electrical becomes GREEN |
| Save a note titled WDL553JM_battery: battery replaced | `log_technical_note`; the note appears in `diagnostics://notes/` |
| Promote YTE779WF | Refused: the chassis is RED |
| Promote YLW002BB | The chassis is YELLOW: your client shows a confirmation form. Without the form, the promotion is suspended |
| Promote GRN001AA | Promoted: every area is GREEN |
| I replaced the CAN gateway of LAE448LW, record it | `log_intervention` on the electrical area |
| The CAN bus of LAE448LW now has 0 errors | `update_diagnostic_parameters`: your client asks you to confirm, then every area is GREEN |
| Promote LAE448LW | Paused: the ADAS score 96 is GREEN with only 94.5% probability, so it must be measured again |
| I measured the ADAS score of LAE448LW again: 97 | `record_repeat_reading`: your client asks you to confirm; the mean, 96.5, is GREEN with 99.97% probability |
| Promote LAE448LW | Promoted |
| Sell GRN001AA to Customer 005, CUST-005, 21000 euros, dealer Ferus North | `register_sale` |
| Sell GRN001AA again | Refused: already sold |
| How is production going? | `fleet_stats` |
| Generate the repair report of WDL553JM | `generate_repair_report` |

Files change only in `data/work/`. Start again with `--reset-data`.
