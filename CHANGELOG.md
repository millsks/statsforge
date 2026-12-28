# Changelog

Each release lists what changed in the whole project. So far only the `statsforge` package is published, and the part of it that works on its own is the SAS program scanner.

## 0.1.0 - 2026-12-28

### Features

- Add the first working version of Statsforge ([452690b](https://github.com/millsks/statsforge/commit/452690bf1420f05ba6f8df419fd0ae7c99944504))
- Support Windows developers and build images on UBI 9 ([9cb452d](https://github.com/millsks/statsforge/commit/9cb452d5f3b2f0fb90c9386b0e654a414e019da4))
- **deploy:** Run the application as one image and one Deployment ([2f46353](https://github.com/millsks/statsforge/commit/2f463539923e303acf166daef518f88c292bea99))
- **cli:** Run all of Statsforge locally with one setup and one start command ([99f403b](https://github.com/millsks/statsforge/commit/99f403ba9aee1daf970255ddc6d7cdb21b9308c3))
- **packs:** Let people add packages with their own Pixi projects ([893f785](https://github.com/millsks/statsforge/commit/893f7855bf1e647b5a70d9022969d2b453548ad2))
- **packs:** Fetch private packages through a package gateway ([090187e](https://github.com/millsks/statsforge/commit/090187e02a5d3c4d513dd2d7ef0547a81a2616fd))
- **packs:** Support Artifactory's download redirects and address layout ([939fbd0](https://github.com/millsks/statsforge/commit/939fbd0469272fded7da4618b543a656fd2b4600))
- **scan:** Add a scanner for SAS programs ([06cef7f](https://github.com/millsks/statsforge/commit/06cef7f98bfc296d576de8a43352b7d2897fe9f4))
- **compare:** Compare results with SAS output ([e1a8d16](https://github.com/millsks/statsforge/commit/e1a8d161e019ff1c857098cce3107857731e9847))
- **deploy:** Read application secrets from files ([b92c8e9](https://github.com/millsks/statsforge/commit/b92c8e982adc8e8fffc922d9107f517d4715d5df))

### Bug Fixes

- **hub:** Keep a session's settings files inside its home folder ([aa021bc](https://github.com/millsks/statsforge/commit/aa021bc63c66ac6435640e6b503aab4ab84c7bf5))
- **sas:** Read unusual SAS files correctly ([8c691f1](https://github.com/millsks/statsforge/commit/8c691f190b23be3ff65b6b78cc12f638e228b19b))

### Documentation

- License Statsforge under Apache 2.0 ([81073ee](https://github.com/millsks/statsforge/commit/81073eeabd6fb34b1b583c8216d95f03a8c329d3))
- Add the architecture, decision log and guides ([9ef65a6](https://github.com/millsks/statsforge/commit/9ef65a65181f0e3d611496ccf138e7a817f02210))
- Record that SAS drives are read-only ([93197f8](https://github.com/millsks/statsforge/commit/93197f899e82178dd1c0f896008a9c0f7bafb129))
- List every process and port, and test that the guide stays right ([77affb6](https://github.com/millsks/statsforge/commit/77affb6f5566da0e796beaf84941c0b929bb9174))
- Record the decision on adding packages ([598db79](https://github.com/millsks/statsforge/commit/598db795a83fce76b063bc67a090a500f2fc0f90))
- Name pixi-kernel in the decision on adding packages ([d9c6fb8](https://github.com/millsks/statsforge/commit/d9c6fb84f1380c6c8664acdb72197b008b66b0af))
- Add the Meet Statsforge infographic ([afaa7a8](https://github.com/millsks/statsforge/commit/afaa7a832d9fc7ce2971e585518aabbc3ede01e9))
- Add the Statsforge logo ([695e5c4](https://github.com/millsks/statsforge/commit/695e5c4aa8659103b29e3b8943d7e38704187540))
- Show the logo at the top of the README ([e078327](https://github.com/millsks/statsforge/commit/e07832733bf9c3a05e9e52e992e286f500acf42c))
- Add the application mockup ([3a5e146](https://github.com/millsks/statsforge/commit/3a5e1464c94c7423f6693b772e3087234390db6b))
- Show the roadmap as a six-month timeline ([6eecce4](https://github.com/millsks/statsforge/commit/6eecce42db51fa2144a326a0f525a4101a3e7700))
- **examples:** Add example SAS programs ([a10816e](https://github.com/millsks/statsforge/commit/a10816e88ccf4d7c824521b579416ff9587edf49))
- Add contributing and security policies ([a0e1b8d](https://github.com/millsks/statsforge/commit/a0e1b8d78a4ccadd0a42aeb1e9d32fc9a7450396))
- **demos:** Add demo recordings made from scripts ([9995038](https://github.com/millsks/statsforge/commit/99950385326f80e9498fc801475aaeaa6092aa63))

### Testing

- Fix the setup on Windows ([2688954](https://github.com/millsks/statsforge/commit/2688954c407866905e373ea448f72cbabfd128d9))
- **hub:** Skip the database tests where the hub can't run ([ffcd703](https://github.com/millsks/statsforge/commit/ffcd703caaa1219e0dae9147fb86b19e50dcb67b))
- **cli:** Skip the local command tests on Windows ([1936059](https://github.com/millsks/statsforge/commit/193605963c0e377dfa0c2bcf9a8a605a1a4d6c78))
- **scan:** Use a file name that Windows allows ([d4da1fc](https://github.com/millsks/statsforge/commit/d4da1fc9c8c7350c9ab11c08f47b1a05bcd3ac8e))

### CI and Build

- Test the README's steps and document local commands ([e237ed9](https://github.com/millsks/statsforge/commit/e237ed92a87778a42b61c5cb152d59a9b264f6dc))
- **release:** Prepare the statsforge package for PyPI ([ffb5d1a](https://github.com/millsks/statsforge/commit/ffb5d1a0aa191e692d1d2bf238f7b9438adb3e59))
- **release:** Write the changelog with git-cliff ([79f1d73](https://github.com/millsks/statsforge/commit/79f1d73a20a951648f5d9dd62c78cb38533f79d8))
- Add the CI result check the branch rule asks for ([395733b](https://github.com/millsks/statsforge/commit/395733bf303f0ad6a73c34a29ceb62e7b73d103b))
- **release:** Release from a workflow, as pixi-sbom does ([505be08](https://github.com/millsks/statsforge/commit/505be08eca144fa6a8c4fde279c538d85c2804e8))
