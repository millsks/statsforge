/* Shows how SAS formats look, so that Statsforge can be checked against them. All the data is made up.         */
/* Set the folder, run the program, and send back everything in the folder. README.md explains the rest.        */

%let folder = /change/this/to/another/empty/folder;

libname out "&folder";
options nofmterr;

data out.numbers;
  length best12 best8 w12 w14_2 comma20 dollar20 commax20 percent20 percntn negparen z20 $40;
  do x = 0, 1, -1, 2.5, -2.5, 0.125, 1.005, 1234.5,
    -1234.565, 1234567.891, 1/3, 2/3, 0.1+0.2, -0.001, 0.0001234567, 1.234567891e-05,
    1.5e-07, 99999.995, 1000000000.0, 123456789012, 1234567890123456, 1e+20, -1000000000000000.0;
    best12 = left(put(x, best12.));
    best8 = left(put(x, best8.));
    w12 = left(put(x, 12.));
    w14_2 = left(put(x, 14.2));
    comma20 = left(put(x, comma20.2));
    dollar20 = left(put(x, dollar20.2));
    commax20 = left(put(x, commax20.2));
    percent20 = left(put(x, percent20.1));
    percntn = left(put(x, percentn20.1));
    negparen = left(put(x, negparen20.2));
    z20 = left(put(x, z20.2));
    output;
  end;
run;

data out.dates;
  length date5 date7 date9 date11 mmddyy6 mmddyy8 mmddyy10 ddmmyy10 ddmmyyp10 yymmdd8 yymmdd10 yymmddn8 monyy5 monyy7 yymm7 yymmd7 yymmn6 yyq4 yyq6 year2 year4 month2 day2 qtr1 weekday1 monname9 downame9 worddate12 worddate18 worddatx18 weekdate29 weekdatx29 julian5 julian7 $40;
  do d = 0, 1, -1, 21915, 24137, 24166, 24200, 24471,
    -36524;
    date5 = left(put(d, date5.));
    date7 = left(put(d, date7.));
    date9 = left(put(d, date9.));
    date11 = left(put(d, date11.));
    mmddyy6 = left(put(d, mmddyy6.));
    mmddyy8 = left(put(d, mmddyy8.));
    mmddyy10 = left(put(d, mmddyy10.));
    ddmmyy10 = left(put(d, ddmmyy10.));
    ddmmyyp10 = left(put(d, ddmmyyp10.));
    yymmdd8 = left(put(d, yymmdd8.));
    yymmdd10 = left(put(d, yymmdd10.));
    yymmddn8 = left(put(d, yymmddn8.));
    monyy5 = left(put(d, monyy5.));
    monyy7 = left(put(d, monyy7.));
    yymm7 = left(put(d, yymm7.));
    yymmd7 = left(put(d, yymmd7.));
    yymmn6 = left(put(d, yymmn6.));
    yyq4 = left(put(d, yyq4.));
    yyq6 = left(put(d, yyq6.));
    year2 = left(put(d, year2.));
    year4 = left(put(d, year4.));
    month2 = left(put(d, month2.));
    day2 = left(put(d, day2.));
    qtr1 = left(put(d, qtr1.));
    weekday1 = left(put(d, weekday1.));
    monname9 = left(put(d, monname9.));
    downame9 = left(put(d, downame9.));
    worddate12 = left(put(d, worddate12.));
    worddate18 = left(put(d, worddate18.));
    worddatx18 = left(put(d, worddatx18.));
    weekdate29 = left(put(d, weekdate29.));
    weekdatx29 = left(put(d, weekdatx29.));
    julian5 = left(put(d, julian5.));
    julian7 = left(put(d, julian7.));
    output;
  end;
run;

data out.moments;
  length dt16 dt18 dt19 dt20 dt22_2 dtdate9 iso $40;
  do m = 0, 0.5, 59.996, -1, 45045.25, 1893456000, 2085507605.25, 2085523199.75;
    dt16 = left(put(m, datetime16.));
    dt18 = left(put(m, datetime18.));
    dt19 = left(put(m, datetime19.));
    dt20 = left(put(m, datetime20.));
    dt22_2 = left(put(m, datetime22.2));
    dtdate9 = left(put(m, dtdate9.));
    iso = left(put(m, e8601dt19.));
    output;
  end;
run;

data out.clocks;
  length time8 time11_2 hhmm5 tod8 $40;
  do t = 0, 29, 30, 59, 3599, 32850, 45045.25, 86399;
    time8 = left(put(t, time8.));
    time11_2 = left(put(t, time11.2));
    hhmm5 = left(put(t, hhmm5.));
    tod8 = left(put(t, tod8.));
    output;
  end;
run;

proc format cntlout=out.control;
  value band
    .          = 'Unknown'
    low -< 600 = 'Below 600'
    600 -< 720 = '600 to 719'
    720 - high = '720 and above';
run;

data out.bands;
  length band $40;
  do s = ., 0, 599, 599.9999999999999, 600, 719.5, 720, 720.0000000000001,
    850, -5;
    band = left(put(s, band.));
    output;
  end;
run;

/* Which SAS made this. */
data out.about;
  length version $40 system $40 encoding $40;
  version = "&sysvlong";
  system = "&sysscpl";
  encoding = "&sysencoding";
run;
