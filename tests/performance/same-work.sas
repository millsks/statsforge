/* The same work as work.py, to compare. FULLSTIMER writes the time and memory of each step to the log.

   Some SAS licenses limit who may see such times. Check yours before you share them. */

options fullstimer;
%let rows = 1000000;

data trades;
  call streaminit(62);
  length region $8;
  array names[10] $8 _temporary_
    ('EAST' 'WEST' 'NORTH' 'SOUTH' 'CENTRAL' 'ABROAD' 'ONLINE' 'BRANCH' 'PARTNER' 'OTHER');
  do n = 1 to &rows;
    customer = rand('integer', 0, &rows / 10 - 1);
    region = names[rand('integer', 1, 10)];
    amount = round(rand('gamma', 2) * 500, 0.01);
    balance = round(rand('normal', 5000, 1500), 0.01);
    age = rand('integer', 18, 89);
    score = round(rand('normal', 650, 80), 0.1);
    risk = round(0.02 * amount - 0.001 * balance + 0.1 * age - 0.01 * score + rand('normal', 0, 5), 0.001);
    output;
  end;
  drop n;
run;

data customers;
  do customer = 0 to &rows / 10 - 1;
    segment = mod(customer, 7);
    since = 1990 + mod(customer, 35);
    output;
  end;
run;

/* Sort by three columns */
proc sort data=trades out=sorted; by region customer amount; run;

/* Join with customers. SAS has to sort first, so add both steps. */
proc sort data=trades out=by_customer; by customer; run;
data joined; merge by_customer customers; by customer; run;

/* Summarize by region */
proc means data=trades n mean std min max median; class region; var amount balance; run;

/* Count by region */
proc freq data=trades; tables region; run;

/* Regression on four columns */
proc reg data=trades plots=none; model risk = amount balance age score; run; quit;
