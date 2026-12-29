# Testing/digging

## Intro

You don't need to know how to code to help here.
Test stuff, break it, dig a bit and open an [issue](https://github.com/h8d13/archinstoo/issues) with what you found.

## Repro

Usually a bug means being able to reproduce it consistently.
This in a clean VM setup or actual hardware encountered.
Keep the `install.log` and the config used, see [JSON file / logs](https://github.com/h8d13/archinstoo/blob/master/.github/CONFIG.md).

## Digging

Finding a fix usually means finding the code path then from there
looking for `man` pages or documentation/source code of said tool.
The commands that ran are in `cmd_history.txt` and their output in `cmd_output.txt`,
next to `install.log` (not copied to the installed system, grab them before reboot).

## Fixing

Small PRs, with the repro attached in body makes sense directly.
Run the same repro before and after the fix, commands are in [Contributing](https://github.com/h8d13/archinstoo/blob/master/.github/CONTRIBUTING.md).
