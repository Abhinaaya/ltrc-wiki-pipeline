# How we create articles on the LTRC SciWiki

Prepared by Abhinaya, 30 November 2026

## 1. What this document is for

This note explains how I bring English Wikipedia science articles into the LTRC SciWiki (ltrc.sciwiki.in) as Telugu articles, using the scripts in our project folder. It is written so that anyone on the team can follow it from the first step to the last, and so we can use the same scripts again for another topic, another language, or another batch of articles.

The one thing I kept in mind throughout is that an article is only done when the page people actually see on the wiki is complete. It is not enough for the upload to be accepted. The text, the images, the formatting and the references all have to show up properly, so the scripts check the finished page as well.

The code is on GitHub: https://github.com/Abhinaaya/ltrc-wiki-pipeline

## 2. The idea in short

The work happens in four stages, and each stage has its own script. Each one saves its result in a folder, so if something stops halfway we can run it again and it carries on from where it left off.

The first script, 01_collect.py, makes the list of articles. It reads a Wikipedia list page, such as the list of biomolecules, and writes the article names and their numbers to data/articles.csv.

The second script, 02_download.py, downloads the English text of each article into data/raw. It also turns the info box on the right of the Wikipedia page into a simple table and keeps its picture.

The third script, 03_translate.py, translates every article into Telugu using Google Gemini. The translated text goes into data/translated, together with a Telugu title for each page.

The fourth script, 04_upload.py, cleans the translated text so that it works on our wiki, uploads it, and then checks the page that appears on the wiki.

Besides these four, a few helper files do the detailed work: sanitize.py (the cleaning), wiki_api.py (talking to the wiki and logging in), verify_render.py (checking the finished page), and import_images.py (dealing with pictures that our wiki cannot show). You do not run these yourself, apart from verify_render.py and import_images.py when you want a check.

## 3. Why a cleaning step is needed

Wikipedia articles depend on thousands of small building blocks called templates. They produce things like citations, the reference list, and the boxes at the bottom of a page. Our wiki does not have any of them. If a template is simply copied across, the wiki shows a red link and the information inside it is lost.

So before upload, every template is converted into plain text and links that our wiki understands. A citation, for example, becomes a normal line with the authors, title, journal, year, links to the DOI and PubMed entry, and so on. About 170 templates are handled this way. For templates we do not recognise, the text inside is kept rather than thrown away, and the script tells us which ones they were.

## 4. Getting set up (once only)

You need Python 3.10 or newer. Open PowerShell in the project folder and run these lines once on a new computer:

```powershell
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
```

After that, you only need the second line, venv\Scripts\activate, each time you open a new PowerShell window.

Next, put your own Gemini key in a file called .env, in this form: GEMINI_API_KEY=your key. Keep this file private and never send it to anyone. For the wiki you use your own account. The password is never saved anywhere. The upload script asks you to type it when it needs it.

Finally, run the tests once to be sure everything is in order. The last line of the output should say OK.

```powershell
python -m unittest discover -s tests
```

## 5. Settings for each run

Everything you may need to change is in config.py. The main settings are the topic (the Wikipedia list the articles come from), the language, your range of article numbers, how many articles to handle, your wiki user name, and the short source note that is added at the bottom of every page.

Each team member has a separate block of 5,000 numbers so that two people never write to the same page. For my batch the range is 30801 to 30900, which is 100 articles. If you translate into a language other than Telugu, also change the few phrases in template_handlers.py under LABELS, such as the wording of "as of".

## 6. The step-by-step process

Open PowerShell in the project folder and activate the virtual environment first.

**Step 1: make the article list.**

```powershell
python 01_collect.py
```

This creates data/articles.csv. Pages that are not real articles, such as disambiguation pages or very short pages, are skipped.

**Step 2: download the English text.**

```powershell
python 02_download.py
```

The files appear in data/raw. If a file already exists it is skipped, so you can safely run this again.

**Step 3: translate.**

```powershell
python 03_translate.py
```

This is the slow step, because every article is sent to Gemini in pieces. You can stop it at any time and run it again later. Pieces that are already done are not repeated.

While it runs, you may see messages such as "503 UNAVAILABLE" or "Gemini dropped some protected pieces". The first one only means Google is busy, and the script waits and tries again by itself. The second one is also handled by the script, which puts the missing item back or translates that part again in smaller pieces. If an article still ends with FAILED, simply run the script once more.

Before translation, the script hides the parts that must not be touched, such as references, formulas and image links, and puts them back afterwards. After translation, it compares the result with the English original to make sure nothing was lost or damaged.

**Step 4: preview, without writing anything.**

```powershell
python 04_upload.py --preview
```

This is a dry run. For each article it shows what would be created, what was repaired, and whether the page would display properly. The exact text that would be uploaded is saved in data/sanitized, and you can open those files to read them.

**Step 5: upload.**

Start with two or three articles and look at them on the wiki:

```powershell
python 04_upload.py --live --ids 30801-30803
```

If they look right, upload the whole batch:

```powershell
python 04_upload.py --live
```

The script asks for your wiki password. Existing pages are never changed unless you ask for it with the option --update-existing. If something fails, fix the cause and upload only the failed ones with:

```powershell
python 04_upload.py --live --retry-failed
```

**Step 6: check the result.**

```powershell
python verify_render.py --live 30808 30865
python import_images.py
```

The first line opens the pages that are live and reports any problem, such as a reference error or a broken image. The second line lists pictures that exist only on English Wikipedia and so do not appear on our wiki.

## 7. What the upload script protects you from

The upload script has several safety habits built in, because the wiki is shared. It does a dry run unless you say --live. It will not overwrite an existing page, and it will not overwrite a page last edited by someone else, unless you tell it to. If two articles end up with the same Telugu title, the second one is skipped so that the first is not replaced. After each upload it reads the page back and checks that it matches what was sent. And if the cleaning step has removed a large part of an article's text, it refuses to upload that article and tells you why.

## 8. The login problem and how it was solved

In my first batch of 100 articles, about half failed with the message "Invalid CSRF token". The old script logged in once and used the same token for the whole batch. When the wiki stopped accepting that login partway through, every later article failed.

The new upload code checks its login before every save, gets a fresh token when needed, and logs in again if the session has expired. It also waits and retries when the network is slow or the server is busy. Problems that cannot be fixed by retrying, such as a protected page, are reported with the wiki's own error code instead of being repeated.

## 9. If part of a batch has failed

First run python 04_upload.py --preview to see which pages are new and which already exist. Then python 04_upload.py --live creates only the pages that do not exist yet. If some articles were never translated, they are listed as "not processable". Run 03_translate.py for them and then upload again. If you also want to replace pages that were uploaded earlier with the corrected versions, add --update-existing.

## 10. Common messages and what to do

If the login fails, retype the password carefully. If an upload says FAILED, the message includes a code from the wiki such as protectedpage or captcha, which tells you the cause. If you see "content-loss guard", the cleaning step removed a lot of text, so open the file in data/sanitized and look before going further. If you see lines starting with RENDER CHECK, the page was saved but something on it does not look right. If an image shows as a red link, run import_images.py. If you see "same title as another article", the upload script skipped the page on purpose to avoid overwriting.

## 11. Using this for a new topic or language

Copy the project folder, but not the .env file. Change config.py to your topic, language, number range and user name, and change the phrases in template_handlers.py if the language is different. Run the tests, then follow steps 1 to 6 above. If the report shows a template that appears often and has no handler, it is worth adding one in template_handlers.py with a small test, so that every later batch benefits.

## 12. Things that cannot be carried over

A few things cannot be reproduced on our wiki. Pictures that exist only on English Wikipedia and are marked non-free cannot be copied. Sound files show only as a link. The navigation boxes at the bottom of Wikipedia pages, and anything produced by Wikipedia's own programming modules, cannot be recreated. A few reference templates keep their details only inside Wikipedia itself, so we keep what the article gives us but not the hidden part. And links inside the Telugu text may lead to pages that do not exist on our wiki yet, so they appear red until those pages are written.

## 13. Commands in one place

```powershell
cd C:\Scikiwiki\wikipedia-sciwiki-pipeline
venv\Scripts\activate
python 01_collect.py
python 02_download.py
python 03_translate.py
python -m unittest discover -s tests
python 04_upload.py --preview
python 04_upload.py --live --ids 30801-30803
python 04_upload.py --live
python 04_upload.py --live --retry-failed
python verify_render.py --live 30808
```

A last reminder: never write the wiki password or the Gemini key into any file, email or chat. The .env file stays on your own computer.
