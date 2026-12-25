# Release review: 0.182.0 (photos in every upload, plans behind the paper form)

The review ran on 2026-12-24. Three independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to the change against 0.181.0. Each of the two features had two review rounds of its own while it was built.

**Counts:** critical 0, high 0, medium 3, low 4, info 2, each point counted once. None of the 53 claims was found broken: 11 were read in depth, 4 for what this release changes, 31 spot-checked and 7, whose code it does not touch, were not read again. bandit and pip-audit report nothing beyond the recorded exception.

## Fixed in this release

- **EXP-001, SEC-002 (medium):** a program started to open somebody's file could read the settings of the process that started it. The web site's and the worker's processes are now closed to it (`shut_out_children`), also for the older PDF readers.
- **EXP-002, SEC-004 (medium):** the sheets were put behind the form in the web process, where a few tiny PDFs took over 1 GB of memory or stopped the form. That now happens in the limited process, and if it fails the form is printed alone and names the files.
- **EXP-003 (medium):** photos being converted could hold every web thread. At most two uploads in each process convert or wait; the next is asked to try again.
- **SEC-001, BUG-003 (low):** a HEIC photo in a vendor review, volunteer turn or inspection is converted in the limited process too.
- **SEC-003, EXP-004 (low):** attached files, details and the camera data of pictures inside a PDF are not copied to the printed sheets.
- **BUG-001 (low):** a WebP photo that needs no turning keeps its date and place.
- **BUG-002 (low):** an emailed amendment ballot stays in the Inbox when another photo in the email was not kept.
- **SEC-005 (info):** the release notes say that an email keeps the photo it brought.

## Left for later (#635)

- BUG-002 for the ARC paper form, which a person checks in any case (low).
- What is left of EXP-003: photos added to a draft request are converted while that request is locked (low).
- BUG-004: printed photos drop their color profile (info).

## Not reviewed

A real iPhone or Windows upload and an email from an iPhone: both need a person on the test portal (MAN-1600).
