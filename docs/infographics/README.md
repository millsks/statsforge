# Infographics

Pages that explain Statsforge visually. Each one is a single HTML file.

**To view one:** GitHub shows HTML files as code, so download the file, or clone the repository, and open it in a browser. The pages load their typefaces from Google Fonts and fall back to standard ones offline.

## Meet Statsforge

[![The top of the page: what Statsforge is, and which of its 32 parts are built](meet-statsforge.png)](meet-statsforge.html)

What Statsforge is, how it stands in for SAS, who it's for, and what is built or planned. People can switch between today and the full platform, and pick a made-up person to see which data they can reach.

## Inside Statsforge

[![The top of the page: a map of every part of the system, with the hub selected](inside-statsforge.png)](inside-statsforge.html)

A training guide to the code base, from novice to pro. It's for people who will run, change or fix Statsforge. Nine modules have diagrams, labs and short reviews. The page also has a searchable code map, a problem finder, commands, ports, settings and a glossary.

## Keep them current

**Inside Statsforge:**

- `tests/test_infographics.py` checks that every file and function the page names exists, and that its SAS and Python examples match the [conversion guide](../guides/convert-sas-programs.md). If it fails, change the lists near the end of the HTML file.
- When a feature is added, update "What you can use now", the code map and the glossary.
- Change the date at the top of the page after checking the rest against the code.

**Meet Statsforge:**

- When a part is finished, change its stage in the list near the end of the file: `0` is built, `1` is next and `2` is planned. The count updates by itself.
- Update the "SAS to Statsforge" table in the same pull request.
- Check the six-month roadmap each month. Its steps, dates and tasks are in the list named `T`. The dates are a proposal, so change them when the plan changes. A task ends in `2` when it's done, or in `1` and a few words when it's partly done.
- Replace `meet-statsforge.png` if the top of the page changes.

**Both:**

- Mark something as built only when it works, and keep the notes that say where it has been tested.
- Use only made-up people, teams and data.

## Colors

The palette is called Tempered Steel, after the colors steel turns as it is tempered.

| Color | Light mode | Dark mode | Used for |
| --- | --- | --- | --- |
| Steel blue | `#2A6080` | `#357299` | The main color, and anything built |
| Straw | `#EBCB7C` | `#EBCB7C` | Next, partly done or takes work |
| Plum | `#74466C` | `#DCAED3` | Links, and data a person can open |
| Deep iron | `#1F3440` | `#0C1114` | The top bar |
| Ink | `#1C2830` | `#EDF0EE` | Text |
| Stone | `#F5F4F0` | `#1A2227` | Background bands |
