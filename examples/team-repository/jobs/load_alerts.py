from statsforge_sas import lib

# The same name in every environment. Its settings say which database that is.
alerts = lib("warehouse")["alerts"].read()
if alerts.empty:
    raise SystemExit("There are no alerts, so something before this went wrong.")
lib("warehouse")["alerts_today"].save(alerts)
print(f"Kept {len(alerts)} alerts")
