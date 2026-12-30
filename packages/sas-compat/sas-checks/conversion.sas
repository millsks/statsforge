/* Runs the SAS code in the conversion guide, so that its Python can be checked against it. All the data is made up. */
/* Set the folder, run the program, and send back everything in the folder. README.md explains the rest.            */
/* A test checks that this has the same code as docs/guides/convert-sas-programs.md.                                */

%let folder = /change/this/to/a/third/empty/folder;

libname out "&folder";

data customers;
  length region $5;
  input customer_id region $ score;
  datalines;
1001 EAST 640
1002 WEST 580
1003 EAST .
1004 . 720
;
run;

data payments;
  length type $1;
  input customer_id paid :yymmdd10. type $ amount;
  format paid date9.;
  datalines;
1001 2026-01-05 D 120
1001 2026-01-20 D 150.5
1002 2026-01-09 P 980
1002 2026-02-11 D .
1003 2026-02-01 D 43.25
1005 2026-02-03 P 15
;
run;

proc sql;
  create table joined as
  select c.region, p.type
  from customers as c inner join payments as p on c.customer_id = p.customer_id;
quit;

/* --- From the guide ---------------------------------------------------------------------------- */

data deposits;
  set payments;
  where type = 'D';
  fee = amount * 0.01;
  drop type;
run;

data bands;
  set customers;
  length band $8;
  if missing(score) then band = 'Unknown';
  else if score < 600 then band = 'Low';
  else if score < 700 then band = 'Medium';
  else band = 'High';
  keep customer_id score band;
run;

data large small;
  set payments;
  if amount >= 100 then output large;
  else output small;
run;

data everything;
  set large small;
run;

proc sort data=payments out=ordered;
  by customer_id paid;
run;

data latest;
  set ordered;
  by customer_id;
  if last.customer_id;
run;

proc sql;
  create table totals as
  select c.region,
         count(p.amount) as n,
         sum(p.amount) as total,
         calculated total / calculated n as average
  from customers as c
       inner join payments as p
       on c.customer_id = p.customer_id
  group by c.region
  order by total desc;
quit;

proc means data=payments nway noprint;
  class type;
  var amount;
  output out=stats(drop=_type_ _freq_)
    n=n nmiss=nmiss mean=mean std=std median=median sum=sum;
run;

proc means data=payments nway noprint;
  class paid;
  format paid monyy7.;
  var amount;
  output out=monthly(drop=_type_ _freq_) sum=total;
run;

proc freq data=customers;
  where not missing(region);
  tables region / out=regions;
run;

proc freq data=joined;
  tables region * type / chisq;
run;

/* --- The chi-square test, saved ---------------------------------------------------------------- */

proc freq data=joined noprint;
  tables region * type / chisq;
  output out=chi(keep=_pchi_ p_pchi) chisq;
run;

/* --- The functions ----------------------------------------------------------------------------- */

data functions;
  length name $10 first last code $5 typed day $10 f01 f02 f03 f04 f06 f07 f08 f11 f13 $20;
  name = '  Ann Lee '; first = 'Ann'; last = 'Lee'; code = 'A-101'; typed = '1,234.5'; day = '01/31/2026';
  amount = 1234.565; loss = -7; date = '31JAN2026'd; month = 1; year = 2026; q1 = 10; q2 = .;
  f01 = strip(name);
  f02 = upcase(first);
  f03 = substr(code, 3, 2);
  f04 = scan(code, 2, '-');
  f05 = index(code, '-');
  f06 = compress(code, '-');
  f07 = tranwrd(code, 'A', 'B');
  f08 = catx(' ', first, last);
  f09 = length(first);
  f10 = input(typed, comma10.);
  f11 = put(amount, dollar12.2);
  f12 = input(day, mmddyy10.);
  f13 = put(date, date9.);
  f14 = year(date);
  f15 = weekday(date);
  f16 = mdy(month, 1, year);
  f17 = intnx('month', date, 1, 'same');
  f18 = round(amount, 0.01);
  f19 = mod(loss, 3);
  f20 = int(loss / 2);
  f21 = coalesce(q2, q1);
  f22 = sum(q1, q2);
  f23 = q1 + q2;
  format f12 f16 f17 date9.;
  keep f01-f23;
run;

/* --- Rounding ---------------------------------------------------------------------------------- */

data rounding;
  do x = 0.5, 1.5, 2.5, -2.5, 0, -0.4, 1.005, 2.675, 1234.565, -1234.565, 0.285, 1.45, 8.345, 33.335, 1e9 + 0.5, 12.5;
    whole = round(x);
    cents = round(x, 0.01);
    tens = round(x, 10);
    twentieth = round(x, 0.05);
    output;
  end;
run;

/* Which SAS made this. */
data about;
  length version $40 system $40 encoding $40;
  version = "&sysvlong";
  system = "&sysscpl";
  encoding = "&sysencoding";
run;

proc copy in=work out=out;
  select deposits bands large small everything latest totals stats monthly regions chi functions rounding about;
run;
