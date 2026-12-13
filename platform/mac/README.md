# Build Gajim on macOS

Use the Bash script (`build.sh`) to build and run Gajim on Mac OS.

## Requirements for this script

You just need [Brew](https://brew.sh) (follow instructions on the website) and Bash (installed by default on macOS), the script will install and do the rest.

## Usage

Execute `./build.sh build` from the root directory of this repository.

Afterwards run `./build.sh start` to run Gajim or `./build.sh create-dmg` to create the dmg bundle.

You can pass a branch or tag to the `build` command to build a specific version.

```bash
$ ./build.sh build 2.6.0
```

#### Build in CI mode

Define `GAJIM_CI_BUILD=1` when the script is run in CI, this executes all steps without virtual environment.
