# Four Systems | Implementation and acceptance checklist

Each ID is a toggle in Checklist. Tick a row when you have evidence it worked. “Extension” means future work outside this release.

## S · Antigravity and Supabase
- [ ] S01 Open the extracted folder in Google Antigravity. Check that AGENTS.md is at the root.
- [ ] S02 Read README.md, create a Python virtual environment and install requirements.txt.
- [ ] S03 Pick one routing mode. Use Antigravity alone or add Codex for Build and Review.
- [ ] S04 Create a new personal Supabase Free project. Keep the exam product database separate.
- [ ] S05 Save the database password in your password manager. Never paste it into a prompt.
- [ ] S06 Open Connect and select Session pooler, port 5432. Copy the host and project reference.
- [ ] S07 Download the database root certificate to a stable private path outside this folder.
- [ ] S08 Inspect supabase/migrations/001_personal.sql and setup_db.py. Keep four_systems out of exposed schemas.
- [ ] S09 Run setup_db.py once in a private terminal. Verify the project reference before entering the database password.
- [ ] S10 Run python3 manage.py dbcheck. Confirm nine table counts and the restricted login.
- [ ] S11 Decide whether to migrate your existing journal before writing any sample data.
- [ ] S12 Verify imports, paused jobs and the first backup. Keep automation disabled until you have checked the content.

## A · Prepare the Mac
- [ ] A01 Extract the archive once. Keep the project in a stable, private folder under your home directory.
- [ ] A02 Open Terminal. Change to the project folder. Check that ls shows app.py and manage.py.
- [ ] A03 Run python3 --version and confirm Python 3.10 or newer.
- [ ] A04 Run python3 -m unittest. Confirm every test passes.
- [ ] A05 If using the previous journal, close the old app and make a separate database backup.
- [ ] A06 Before opening this release, run transfer.py on a backup of the old journal against an empty database. Skip this step for a fresh start.
- [ ] A07 Run python3 manage.py demo. Confirm no model login is requested.
- [ ] A08 Run python3 app.py and open Jobs. Verify four Sample entries.
- [ ] A09 Check that Study, Build, Create and Review still open.
- [ ] A10 Toggle this task twice, then once more. Refresh to check the tick persists.
- [ ] A11 Open outbox/sample-1/draft.txt. Find the source quotes.
- [ ] A12 Open a second Terminal in the same folder for worker commands.

## B · Configure subscription limits (skip B01 to B05 if only using Antigravity)
- [ ] B01 Install Codex CLI from the official instructions. Verify codex --version.
- [ ] B02 Use codex login. Choose Sign in with ChatGPT using the personal Plus account.
- [ ] B03 Run codex login status. Confirm it explicitly identifies ChatGPT.
- [ ] B04 Check ChatGPT usage and remaining credits. Disable automatic credit reload.
- [ ] B05 Decide whether previously purchased credits can be consumed. If not, leave Codex jobs off while such a balance is available.
- [ ] B06 Install the official Antigravity CLI. Verify agy --version.
- [ ] B07 Use agy login. Choose the personal Google account holding Ultra.
- [ ] B08 Check agy login --status and agy usage. Check the account in Antigravity.
- [ ] B09 Set credit overage to Never. Disable automatic top-ups if present.
- [ ] B10 Inspect tool permissions and connected tools. Remove unneeded broad grants.
- [ ] B11 Run python3 manage.py doctor. Verify the selected sign-ins.
- [ ] B12 Review every inbox file and queued job. Remove secrets, API keys, names and private records.
- [ ] B13 Confirm the computer uses your local time zone. Set India time for a Sunday 6 pm IST review.
- [ ] B14 Confirm the project is outside shared folders and public repositories.

## C · Learning assistant
- [ ] C01 Pick one DBMS concept. Write your explanation from memory before consulting AI.
- [ ] C02 Compare it with authorised lecture notes. Copy one relevant passage with the lecture and page number.
- [ ] C03 Put that passage in inbox/study as a UTF-8 text file, or use Jobs.
- [ ] C04 For PDFs, install Poppler. Check pdftotext -v in Terminal.
- [ ] C05 If a PDF contains scans, use OCR first and check the extracted text against the page.
- [ ] C06 Split long material by concept into pieces under 24,000 characters. Include meaningful headings.
- [ ] C07 Run the worker with AI off. Wait three seconds after saving the file. Verify one Queued item.
- [ ] C08 Open Source in Jobs and confirm the right material will be sent.
- [ ] C09 Enable study only with a daily limit of one. Run once and refresh Jobs.
- [ ] C10 Open the draft and check the recap against your source.
- [ ] C11 Check each quote in context and verify all three answers independently.
- [ ] C12 Dismiss a flawed draft. Correct the input and queue the revised source.
- [ ] C13 Approve a verified draft. Confirm three cards appear in Study.
- [ ] C14 Answer the first card aloud before revealing the key.
- [ ] C15 Record the exact misconception for a miss and confirm the card returns tomorrow.
- [ ] C16 Score a correct answer. Verify its first interval is three days.
- [ ] C17 Run the worker again. Open outbox/today.txt and inspect the due list.
- [ ] C18 Repeat the same source. Confirm duplicate content does not trigger a new model call.
- [ ] C19 On Sunday or Monday, open the practice folder in outbox. Try questions.txt before looking at answers.txt.
- [ ] C20 Repeat with a small PDSA example. Explain the complexity without help.

## D · Exam platform development
- [ ] D01 Choose one small feature. Example: retry only incorrectly answered questions.
- [ ] D02 Define who uses it, the initial state, expected result and exclusions.
- [ ] D03 Describe how to handle blanks, skips, repeat attempts and a perfect score.
- [ ] D04 Copy only a relevant sanitised code snippet or a small diff. Use fake student IDs.
- [ ] D05 Write one failing example yourself. Include the expected answer.
- [ ] D06 Queue the brief under Build. Check the assigned provider.
- [ ] D07 Enable Build alongside Study when the next attempt fits your daily limit.
- [ ] D08 Run the worker. Read the acceptance criteria before the code draft.
- [ ] D09 Check the draft against your actual language, framework and schema.
- [ ] D10 Approve the brief into Build. Check that the feature starts at Idea.
- [ ] D11 Create a local feature branch in your own repository.
- [ ] D12 Run baseline tests. Save the actual output.
- [ ] D13 Write cases for all correct, all incorrect, mixed and unanswered inputs.
- [ ] D14 Test that the original attempt score and question order remain unchanged.
- [ ] D15 Implement the smallest change you can explain.
- [ ] D16 Run focused tests and then the wider test suite in a development environment.
- [ ] D17 Review the diff for unrelated edits, private data and unintended writes.
- [ ] D18 If needed, submit the sanitised diff and failed checks as a fresh job.
- [ ] D19 Enter real test results in Build. Mark Tested only after the checks succeed.
- [ ] D20 Try the feature with test data. Confirm how to roll back before release.
- [ ] D21 Deploy through your existing process after review. Record evidence before marking Shipped.
- [ ] D22 Ask one learner to retry a question. Record where they struggled.

## E · Educational reels
- [ ] E01 Choose one beginner misconception from Study. For example, high training accuracy.
- [ ] E02 Write one audience question and a one-sentence learning objective.
- [ ] E03 Add a fact-checked source excerpt, one analogy and an important limitation.
- [ ] E04 Specify Roman Hinglish and a faceless vertical format.
- [ ] E05 Submit the brief in Create. Enable that module with the others you want.
- [ ] E06 Run the worker. Read the alternative hooks.
- [ ] E07 Check five scenes, voice lines, visual directions and caption.
- [ ] E08 Confirm each claim independently. Remove invented numbers and misleading examples.
- [ ] E09 Check the draft subtitles in outbox/job-ID/subtitles.srt.
- [ ] E10 Install optional video tools in a virtual environment. Render the model-free sample first.
- [ ] E11 Confirm the draft is 30 seconds, silent and vertical. Check text for clipping.
- [ ] E12 Export your chosen draft with --video. Open its MP4 in a video editor.
- [ ] E13 Record your own voice and adjust the subtitle times to match it.
- [ ] E14 Add original illustrations or approved assets. Replace the sample title if the topic differs.
- [ ] E15 Review the reel once with sound and once muted on a phone.
- [ ] E16 Approve the draft into Create. Record the final hook and mark Edited.
- [ ] E17 Publish from your own account after checking factual accuracy and rights.
- [ ] E18 Mark Published and record the post date and link in the evidence field.
- [ ] E19 After 48 hours enter views and saves. Record watch time, shares and follows if available.
- [ ] E20 Check that 12 saves on 2,000 views would equal six saves per 1,000 views.
- [ ] E21 Compare similarly aged posts. Decide one variable to change next time.

## F · Weekly planning assistant
- [ ] F01 Add one measurable commitment in Review. Specify a finish condition.
- [ ] F02 Record your actual study results. Avoid entering assumed time as measured time.
- [ ] F03 Update the latest feature stage and its next step.
- [ ] F04 Update the reel log with observed numbers. Leave missing figures blank.
- [ ] F05 Run the worker. Compare outbox/today.txt with the journal.
- [ ] F06 Check the live seven-day summary. Counts are edited records, not a count of releases.
- [ ] F07 Submit a Review job with available hours, exam dates and constraints.
- [ ] F08 Expand its Source. Verify you are comfortable sending the summary to the chosen provider.
- [ ] F09 Check the model's evidence against logged activity.
- [ ] F10 Check uncertainty. Reject invented conclusions about motivation or time spent.
- [ ] F11 Approve up to three realistic goals. Review existing goals first to avoid double scheduling.
- [ ] F12 Confirm the accepted review and new commitments appear in Review.
- [ ] F13 Use the first action of each commitment to plan your next working session.
- [ ] F14 Complete one commitment and verify the next summary reflects the change.
- [ ] F15 Enable automatic weekly review only after checking what it includes.
- [ ] F16 Use the existing Sunday study reminder to open Jobs and check the draft.

## G · Automatic operation and recovery
- [ ] G01 Enable only the modules you want. Start at four attempts per day across both providers.
- [ ] G02 Confirm that the route, daily limit, weekly setting and video setting match your intent.
- [ ] G03 Run one live job per provider before installing the scheduler.
- [ ] G04 Check the output folder and provider usage before and after those runs.
- [ ] G05 Keep the folder and Python interpreter path stable. Install the optional Mac LaunchAgent.
- [ ] G06 Confirm the scheduler ran by checking the modification time of outbox/today.txt.
- [ ] G07 Place one new non-sensitive test note in the study inbox. Refresh after the next interval.
- [ ] G08 Confirm a duplicate file produces no duplicate record.
- [ ] G09 Inspect outbox/inbox-errors.txt after a rejected file.
- [ ] G10 If a provider pauses, check its quota and login. Retry once after correcting the issue.
- [ ] G11 Leave the failed job paused if you want that provider to remain blocked.
- [ ] G12 Practice turning AI off. Check the doctor output before resuming.
- [ ] G13 Make a database backup. Keep a separate copy of source files and approved exports.
- [ ] G14 Test restoration in a separate empty test database before depending on the journal.
- [ ] G15 Confirm the scheduler can be removed. Re-enable it only if wanted.

## H · Optional extensions beyond this release
- [ ] H01 Add source page boundaries to PDF parsing and cite page numbers in generated cards.
- [ ] H02 Add multiple-choice quizzes with stored answer keys and attempt history.
- [ ] H03 Compare automatic grading against manually marked answers before relying on it.
- [ ] H04 Add an interactive timer and grading to the weekly practice paper.
- [ ] H05 Add a read-only Git change summary for one explicitly selected repository.
- [ ] H06 Add a fixed, reviewed local test command for that repository. Keep execution separate from model output.
- [ ] H07 Add an isolated feature branch for proposed patches and show a diff before applying them.
- [ ] H08 Add a publishing integration only after confirming account eligibility and obtaining authorisation.
- [ ] H09 Import approved performance exports and match each record using a stable post identifier.
- [ ] H10 Add watch-time and share-rate comparisons using consistent observation windows.
- [ ] H11 Add a study timer with break and resume. Separate observed time from estimates.
- [ ] H12 Export approved goals to a calendar file and test that importing twice creates no duplicates.
- [ ] H13 Add a monthly retrospective with progress by subject and project.
- [ ] H14 Add configurable record deletion and a retention policy for old drafts.
