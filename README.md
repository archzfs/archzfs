# Zettabyte File System for Arch Linux

[![GitHub Actions Workflow Status](https://img.shields.io/github/actions/workflow/status/archzfs/archzfs/release.yml?branch=master&label=release)](https://github.com/archzfs/archzfs/actions/workflows/release.yml?query=branch%3Amaster++)
[![GitHub Release Date](https://img.shields.io/github/release-date/archzfs/archzfs)](https://github.com/archzfs/archzfs/releases/tag/experimental)

Welcome to the ArchZFS project. This repo contains everything used to deploy ZFS to Arch Linux.

## Overview

Take a look at the [wiki](https://github.com/archzfs/archzfs/wiki) for user
documentation. The [architecture](docs/architecture.md) document describes the
current build and release system, while the [roadmap](docs/roadmap.md) records
maintainer direction and unresolved policy. Contributors and automation agents
should also read the repository's [agent instructions](AGENTS.md).

## Build your own packages

Use a disposable checkout. The privileged container generates packaging files and recursively changes ownership of the mounted checkout. Run these commands from its root on a machine with Docker and network access:

```sh
docker build -t archzfs-builder build-container
docker run --privileged --rm -e FAILOVER_RELEASE_NAME=failover -v "$PWD:/src" archzfs-builder
```

The unsigned Pacman repository is written to `repo/`. As in CI, if a kernel build fails, the builder can copy previously signed packages for that flavour from ArchZFS. To try another released OpenZFS version, change `openzfs_version` and the matching source archive SHA-256 in `conf.sh`. When testing a different version or any change that requires every package to be built locally, pass `-e FAILOVER_RELEASE_NAME=` instead. This makes a failed kernel build visible and avoids mixing modules from the published release with your local utilities.

## Licenses

The license of the Arch Linux package sources is MIT.

The license of ZFS is CDDL.

The license of SPL is LGPL.
