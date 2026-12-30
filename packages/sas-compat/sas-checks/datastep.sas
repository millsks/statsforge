/* Makes small datasets that show how SAS itself behaves, so that Statsforge can be checked against them.       */
/* All the data is made up. Set the folder, run the program, and send back everything in the folder.            */
/* README.md next to this file explains the rest.                                                               */

%let folder = /change/this/to/an/empty/folder;

libname out "&folder";
options msglevel=i;
missing A Z;

/* --- Inputs ------------------------------------------------------------------------------------------------- */

data out.customers;
  infile datalines dsd truncover;
  input id region :$8. shared :$8. score;
  datalines;
1,EAST,c1,590
2,WEST,c2,.
2,WEST,c2b,A
3,,c3,600
5,east,c5,Z
,EAST,c0,720
;
run;

data out.payments;
  infile datalines dsd truncover;
  input id type :$1. amount shared :$8. posted :date9.;
  format posted date9.;
  datalines;
1,D,100.25,p1,31JAN2026
1,P,.,p2,28FEB2026
1,D,-20.5,p3,01MAR2026
2,P,40,p4,29FEB2024
2,D,60,p5,31DEC2025
2,D,.,p6,01JAN2026
4,D,5,p7,11JAN2026
4,P,7.75,p8,17JAN2026
4,P,3,p9,31AUG2025
;
run;

data out.quarters;
  infile datalines dsd truncover;
  input id q1-q4;
  datalines;
1,1,2,3,4
2,1,.,3,.
3,.,.,.,.
4,0,.,-5,2.5
;
run;

/* --- What SAS makes of them --------------------------------------------------------------------------------- */

proc sort data=out.customers out=work.customers;
  by id;
run;

/* A shared column, a table with repeats on each side, and groups that only one table has. */
data out.merged;
  merge work.customers(in=a) out.payments(in=b);
  by id;
  in_customers = a;
  in_payments = b;
run;

data out.merged_back;
  merge out.payments(in=b) work.customers(in=a);
  by id;
  in_customers = a;
  in_payments = b;
run;

data out.merged_three;
  merge out.quarters work.customers(drop=score) out.payments(drop=posted);
  by id;
run;

proc sort data=out.customers out=out.sorted;
  by region descending id;
run;

proc sort data=out.customers out=out.first_rows nodupkey;
  by region;
run;

data out.edges;
  set out.payments;
  by id type notsorted;
  first_id = first.id;
  last_id = last.id;
  first_type = first.type;
  last_type = last.type;
run;

data out.retained;
  set out.payments;
  by id;
  retain low high latest;
  previous = lag(amount);
  before_that = lag2(amount);
  if type = 'D' then previous_d = lag(amount);
  change = dif(amount);
  if first.id then do;
    total = 0;
    count = 0;
    low = .;
    high = .;
    latest = .;
    previous = .;
  end;
  total + amount;
  if not missing(amount) then count + 1;
  low = min(low, amount);
  high = max(high, amount);
  if not missing(amount) then latest = amount;
run;

data out.across;
  set out.quarters;
  total = sum(of q1-q4);
  total_zero = sum(of q1-q4, 0);
  average = mean(of q1-q4);
  lowest = min(of q1-q4);
  highest = max(of q1-q4);
  present = n(of q1-q4);
  absent = nmiss(of q1-q4);
run;

data out.conditions;
  set out.quarters;
  below = (q2 < 2);
  at_most = (q2 <= q4);
  equal = (q2 = q4);
  not_equal = (q2 ne 1);
  negative = (q3 < 0);
run;

data out.dates;
  set out.payments(keep=posted);
  array begins{6} day_b week_b month_b qtr_b semiyear_b year_b;
  array ends{6} day_e week_e month_e qtr_e semiyear_e year_e;
  array sames{6} day_s week_s month_s qtr_s semiyear_s year_s;
  array counts{6} day_n week_n month_n qtr_n semiyear_n year_n;
  array names{6} $8 _temporary_ ('day' 'week' 'month' 'qtr' 'semiyear' 'year');
  do i = 1 to 6;
    begins{i} = intnx(names{i}, posted, 1);
    ends{i} = intnx(names{i}, posted, -2, 'end');
    sames{i} = intnx(names{i}, posted, 13, 'same');
    counts{i} = intck(names{i}, '15JAN2026'd, posted);
  end;
  drop i;
  number = posted;
  moment = dhms(posted, 13, 30, 5.25);
  clock = timepart(moment);
  format day_b--year_s date9. number best12. moment datetime22.2 clock time11.2;
run;

/* Which SAS made this. */
data out.about;
  length version $40 system $40 encoding $40;
  version = "&sysvlong";
  system = "&sysscpl";
  encoding = "&sysencoding";
run;

proc contents data=out._all_ nods;
run;
