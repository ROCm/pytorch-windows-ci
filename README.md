# pytorch-windows-ci

Out-of-tree CI that builds and tests PyTorch with ROCm on AMD Radeon GPUs on Windows.

## Overview

This repository hosts the GitHub Actions workflows and helper scripts for building and testing [PyTorch](https://github.com/pytorch/pytorch) with ROCm on Windows. A run builds a PyTorch wheel against the ROCm SDK on a self-hosted Windows runner with an AMD Radeon GPU, installs the wheel on a clean machine, and runs PyTorch's test suites on the GPU.

It is the downstream half of the [Cross-Repository CI Relay (CRCR)](https://github.com/pytorch/rfcs/blob/master/RFC-0050-Cross-Repository-CI-Relay-for-PyTorch-Out-of-Tree-Backends.md), the mechanism PyTorch uses to let out-of-tree backends run their own CI against upstream changes. The goal is for ROCm on Windows to be built and tested regularly against upstream PyTorch, and later against individual upstream pull requests, with the results visible to PyTorch developers.

How it fits together:

- **Nightly and on demand.** A nightly run builds the tip of `main` of `pytorch/pytorch`. A manual run can build any upstream commit by entering its SHA. This path needs neither the CRCR GitHub App nor an allowlist entry.
- **From upstream pull requests.** The CRCR integration forwards upstream pull request events to this repository through `repository_dispatch`. Pull requests opt in to CI by carrying the  `ciflow/crcr/rocm-windows-ci` label.
- **Trust level.** The repository starts at CRCR level L1: events are forwarded here, and nothing is reported back to PyTorch.

## Status

Project Status: Active Development

- The nightly build workflow builds the PyTorch wheel on the Windows runners against ROCm 10.1.0 from the stable package index.
- The test job runs the `test_torch`, `test_cuda`, `test_autograd`, `test_unary_ufuncs` and `test_binary_ufuncs` suites. The first runs are a baseline with no skip list. The list of tests that must pass, and of known failures, is still to be agreed.
- The connection to CRCR is being set up. The first step is a hello-world workflow that prints the events this repository receives.

## Prerequisites

- Supported operating systems: Windows (x64), on self-hosted runners.
- Supported ROCm versions: ROCm 10.1.0, installed with pip from the stable ROCm package index.
- Supported GPU architectures: `gfx1200` and `gfx1201` (AMD Radeon AI PRO R9700). The targets are an input of the workflows.
- Required toolchain: Git for Windows, Visual Studio 2022 Build Tools with the C++ workload (MSVC, Windows SDK, CMake), and Python 3.12. Long path support is recommended. `.github/scripts/windows-build-env/setup-build-env.ps1` checks for these tools and installs the missing ones.
- External dependencies: [`pytorch/pytorch`](https://github.com/pytorch/pytorch) (cloned with git), the ROCm package index at `https://stable.repo.amd.com/rocm/whl-next/`, and for the CRCR path the CRCR GitHub App and the allowlist in `pytorch/pytorch`.

## Installation

### Package Installation

The wheels are not published to a package index. Each build workflow uploads the wheel as the artifact `pytorch-rocm-windows-wheels-py3.12`, which GitHub keeps for 14 days. To install a downloaded wheel together with the ROCm packages and the GPU kernels for the target architectures:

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

Use `--dry-run` to print the environment and the commands without running them.

## Usage

The workflows are in `.github/workflows/`:

| Workflow                                  | Purpose                                                                                     | Trigger                                                                               |
| ----------------------------------------- | ------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------- |
| `windows-pytorch-rocm-nightly-build.yml`  | Builds the PyTorch wheel with ROCm (build only)                                             | Nightly at 08:30 UTC, or manually                                                     |
| `windows-pytorch-rocm-build-and-test.yml` | Builds the wheel, installs it on a new machine and runs the test suites                     | Manually                                                                              |
| `crcr-hello-world.yml`                    | Prints the CRCR pull request events this repository receives, to check the relay connection | `repository_dispatch`, for pull requests with the label `ciflow/crcr/rocm-windows-ci` |

To build a specific upstream commit, open the **Actions** tab, choose the workflow, select **Run workflow**, and enter the 40-character commit SHA in the `sha` input. Leave it empty to build the tip of `main`. The other inputs set the GPU targets, the ROCm version and package index, the number of parallel compile jobs, and the runner labels.

To have an upstream pull request reach this repository, add the label `ciflow/crcr/rocm-windows-ci` to it in `pytorch/pytorch`. 

## Documentation

- [RFC-0050: Cross-Repository CI Relay for PyTorch Out-of-Tree Backends](https://github.com/pytorch/rfcs/blob/master/RFC-0050-Cross-Repository-CI-Relay-for-PyTorch-Out-of-Tree-Backends.md)
- [Introducing the Cross-Repository CI Relay](https://pytorch.org/blog/introducing-cross-repository-ci-relay-scalable-ci-for-pytorchs-out-of-tree-backends/)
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

| Role           | Contact               |
| -------------- | --------------------- |
| Technical Lead | TODO: Add maintainers |

## License

This project is licensed under the terms described in the [LICENSE](LICENSE) file.
