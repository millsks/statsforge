from alerts import large
from statsforge_sas import jobs, lib

options = jobs.parameters()
found = large(lib("warehouse")["alerts_today"].read(), options["region"], options["smallest"])
lib("warehouse")["large_alerts"].save(found)
print(f"{len(found)} large alerts in {options['region']}, for {jobs.scheduled_time():%Y-%m-%d}")
