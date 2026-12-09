# pytorch-windows-ci

Out-of-tree CI that builds and tests PyTorch with ROCm on AMD Radeon GPUs on Windows.

## Overview

This repository hosts the GitHub Actions workflows and helper scripts for building and testing [PyTorch](https://github.com/pytorch/pytorch) with ROCm on Windows. A run builds a PyTorch wheel against the ROCm SDK on a self-hosted Windows runner with an AMD Radeon GPU, installs the wheel on a clean machine, and runs PyTorch's test suites on the GPU.

It is the downstream half of the [Cross-Repository CI Relay (CRCR)](https://github.com/pytorch/rfcs/blob/master/RFC-0050-Cross-Repository-CI-Relay-for-PyTorch-Out-of-Tree-Backends.md), the mechanism PyTorch uses to let out-of-tree backends run their own CI against upstream changes. The goal is for ROCm on Windows to be built and tested regularly against upstream PyTorch, and later against individual upstream pull requests, with the results visible to PyTorch developers.

How it fits together:

- **Scheduled and on demand.** The top-level workflow builds the tip of `main` of `pytorch/pytorch` several times a day, then tests the wheel. A manual run can build any upstream commit by entering its SHA. This path needs neither the CRCR GitHub App nor an allowlist entry.
- **From upstream pull requests.** The CRCR integration forwards upstream pull request events to this repository through `repository_dispatch`. Pull requests opt in to CI by carrying the `ciflow/crcr/rocm-windows-ci` label.
- **Reporting.** The workflow sends the build and test results to the CRCR relay. The relay accepts them but ignores them at trust level L1.
- **Trust level.** The repository is at CRCR level L1: events are forwarded here, and nothing is shown on the PyTorch HUD. From level L2 on, the results appear on the HUD page of this repository.

## Status

Project Status: Active Development

- The build job builds the PyTorch wheel on the Windows runners against ROCm 10.1.0 from the stable package index.
- The test job installs the wheel and runs PyTorch's `inductor` test config the way upstream's Linux ROCm CI runs it (`test_inductor_shard` in `.ci/pytorch/test.sh`), split into 8 shards by default (the `num_test_shards` input). Upstream's disabled-test and slow-test lists apply. There is no skip list: tests that cannot pass on Windows are to be skipped upstream, so the job fails while they fail. The run summary lists the failed and hung tests.
- The workflow reports the build and test results to the CRCR relay. Level L2 has not been requested yet.
- Known issues:
  - Runners sometimes lose their connection to GitHub during a job ("The self-hosted runner lost communication with the server"). The infrastructure team is investigating.
  - CMake is kept below version 4.5 in `build_pytorch_rocm.py`, because newer versions stop the HIP configure step with "mixed frontend variants" (see [ROCm/TheRock#10421](https://github.com/ROCm/TheRock/issues/10421)).

## Prerequisites

- Supported operating systems: Windows (x64), on self-hosted runners.
- Supported ROCm versions: ROCm 10.1.0, installed with pip from the stable ROCm package index.
- Supported GPU architectures: `gfx1200` and `gfx1201` (AMD Radeon AI PRO R9700). The targets are an input of the workflows.
- Required toolchain: Git for Windows, Visual Studio 2022 Build Tools with the C++ workload (MSVC, Windows SDK, CMake), and Python 3.12. Long path support is recommended. `.github/scripts/windows-build-env/setup-build-env.ps1` checks for these tools and installs the missing ones.
- Test environment: the wheel together with `rocm[libraries,devel,device-gfx1200,device-gfx1201]`, initialized with `python -m rocm_sdk init`. The tests that compile a C++ extension need the Visual Studio environment and the ROCm SDK's `clang-cl` as the C and C++ compiler.
- External dependencies: [`pytorch/pytorch`](https://github.com/pytorch/pytorch) (cloned with git), the ROCm package index at `https://stable.repo.amd.com/rocm/whl-next/`, and for the CRCR path the CRCR GitHub App and the allowlist in `pytorch/pytorch`.

## Installation

### Package Installation

The wheels are not published to a package index. Each build uploads the wheel as the artifact `pytorch-rocm-windows-wheels-py3.12`, which GitHub keeps for 14 days. To install a downloaded wheel together with the ROCm packages and the GPU kernels for the target architectures:

```bash
python -m pip install <path-to-torch-wheel> "rocm[device-gfx1200,device-gfx1201]==10.1.0" --extra-index-url https://stable.repo.amd.com/rocm/whl-next/
```

Verify the installation:

```bash
python -c "import torch; print(torch.__version__); print(torch.version.hip); print(torch.cuda.is_available())"
```

### Build From Source

The workflows call `.github/scripts/windows-rocm-build/build_pytorch_rocm.py`, which installs the ROCm SDK, prepares the PyTorch sources and builds the wheel with `python -m build --wheel --no-isolation`. To run it by hand, start from a Visual Studio x64 developer prompt with a PyTorch checkout:

```bat
python .github\scripts\windows-rocm-build\build_pytorch_rocm.py ^
    --source-dir C:/pytorch ^
    --rocm-arch "gfx1200;gfx1201" ^
    --rocm-version 10.1.0 ^
    --index-url https://stable.repo.amd.com/rocm/whl-next/ ^
    --output-dir C:/out --max-jobs 8 --clean
```

Use `--dry-run` to print the environment and the commands without running them. During the build it prints a heartbeat line every minute (memory, CPU, disk, uptime), which helps to debug a lost runner.

## Usage

The workflows are in `.github/workflows/`:

| Workflow                          | Purpose                                                                                                       | Trigger                                                                                                     |
| --------------------------------- | ------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------- |
| `windows-pytorch-rocm.yml`        | Top-level workflow: resolves the PyTorch commit, builds the wheel, tests it, and reports the results to CRCR  | Schedule, manually, or `repository_dispatch` for pull requests with the label `ciflow/crcr/rocm-windows-ci` |
| `_windows-pytorch-rocm-build.yml` | Reusable workflow that builds the PyTorch wheel with ROCm and uploads it as an artifact                       | Called by `windows-pytorch-rocm.yml`                                                                        |
| `_windows-pytorch-rocm-test.yml`  | Reusable workflow that installs the wheel on a new machine, runs the test suites and uploads the test reports | Called by `windows-pytorch-rocm.yml`                                                                        |
| `crcr-hello-world.yml`            | Prints the CRCR pull request events this repository receives, to check the relay connection                   | `repository_dispatch`, for pull requests with the label `ciflow/crcr/rocm-windows-ci`                       |
| `pre-commit.yml`                  | Runs the pre-commit hooks (formatting and lint)                                                               | Pull requests and pushes to `main`                                                                          |
| `pr-security-scan.yml`            | Security scan of the lines a pull request changes                                                             | Pull requests                                                                                               |
| `weekly-security-scan.yml`        | Security scan of the repository                                                                               | Weekly                                                                                                      |

To build a specific upstream commit, open the **Actions** tab, choose `windows-pytorch-rocm.yml`, select **Run workflow**, and enter the 40-character commit SHA in the `sha` input. A branch or tag name also works, for example to test the branch of a pull request that lives in `ROCm/pytorch`. Leave it empty to build the tip of the default branch of the chosen repository. The other inputs set the repository (`pytorch/pytorch` or `ROCm/pytorch`), the GPU targets, the Python and ROCm versions, the package index, the number of parallel compile jobs, the runner labels, and the number of test shards. A manual run does not report to CRCR.

Every run builds and tests on two sets of runners, `xsj-dispatch` and DevLab dispatch, in two chains of jobs that do not wait for each other (`Build` and `Test`, and `Build (DevLab)` and `Test (DevLab)`). Only the `xsj-dispatch` chain is reported to CRCR. Set `run_devlab` to false in a manual run to skip the DevLab chain.

Each test shard uploads its reports as the artifact `test-reports-py3.12-inductor-<shard>-<num_test_shards>` (`test-reports-py3.12-devlab-inductor-...` for the DevLab chain), and the summary job's run summary lists the failed and hung tests of all shards.

To have an upstream pull request reach this repository, add the label `ciflow/crcr/rocm-windows-ci` to it in `pytorch/pytorch`.

## Documentation

- [RFC-0050: Cross-Repository CI Relay for PyTorch Out-of-Tree Backends](https://github.com/pytorch/rfcs/blob/master/RFC-0050-Cross-Repository-CI-Relay-for-PyTorch-Out-of-Tree-Backends.md)
- [Introducing the Cross-Repository CI Relay](https://pytorch.org/blog/introducing-cross-repository-ci-relay-scalable-ci-for-pytorchs-out-of-tree-backends/)
- [CI integration guide](https://github.com/pytorch/pytorch/blob/main/docs/source/accelerator/ci.md) in `pytorch/pytorch`
- [`pytorch/crcr-test`](https://github.com/pytorch/crcr-test): the CRCR reference implementation and onboarding guide
- [CRCR allowlist](https://github.com/pytorch/pytorch/blob/main/.github/allowlist.yml) in `pytorch/pytorch`
- [`NVIDIA/pytorch-windows-ci`](https://github.com/NVIDIA/pytorch-windows-ci): NVIDIA's CI for PyTorch on Windows, also a CRCR downstream repository
- [`TorchedHat/pytorch-redhat-ci`](https://github.com/TorchedHat/pytorch-redhat-ci): Red Hat's CI for PyTorch on RHEL, also a CRCR downstream repository

## Contributing

Contributions are welcome! Please read [`CONTRIBUTING.md`](CONTRIBUTING.md) for the
development workflow, coding standards, and how to submit pull requests. By
participating you agree to abide by the project's Code of Conduct.

## Security

Please follow [SECURITY.md](SECURITY.md) for reporting vulnerabilities.

## Maintainers

Refer to [CODEOWNERS](.github/CODEOWNERS)

## License

This project is licensed under the terms described in the [LICENSE](LICENSE) file.
