# maven.framefork.org

This repository is the publication step of [framefork](https://github.com/framefork)'s own libraries. A library builds, signs and releases its files in its own repository. From here, the released files are copied into the Maven repository `https://maven.framefork.org`.

The first library is [framefork-gradle-plugins](https://github.com/framefork/framefork-gradle-plugins). The others are on Maven Central.

**The repository is being set up. `https://maven.framefork.org` does not deliver files yet.**

## What is here

- a small record for every published version: which GitHub release of which library it comes from, and the checksums of its files
- the tools that check a release, copy its files and make the index pages

There are no jars and no other build results here. Only framefork's own libraries are published, so this is not a place to submit other projects.

## Using the libraries

The setup for Gradle is in the README of each library. For the build plugins, see [framefork-gradle-plugins](https://github.com/framefork/framefork-gradle-plugins#usage).

If something is wrong with a library, open an issue in the repository of that library.

## License

[Apache License 2.0](LICENSE)
