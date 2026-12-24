# Client files

Put everything the client sent into the project's `requirements/` folder, as it is. Folders inside it are fine.

```powershell
copilot project ingest client/project
```
shows every sentence it found, what it left out, and which files nobody could read.

**The rule:** every file is read, or named as not read. A photo of a whiteboard or a voice message becomes a unit of its own. The plan has to ask about it or list it as out of scope, and nothing can be built from it.

## What it reads

| File | What becomes a requirement |
|---|---|
| `.txt` `.md` | Sentences and list items. A list of single words ("New, Won, Lost") stays together. |
| `.docx` | Text, tables where they stand, text boxes, form fields, footnotes, comments, and text added with "track changes". Deleted text is left out. |
| `.xlsx` `.csv` | One unit per row, with the names of the columns. Notes on cells, and the first formula of every calculated column. Hidden sheets are named, not read. |
| `.pptx` | Slides in their order, tables, speaker notes. |
| `.pdf` | Text, comments and filled forms. Pages that are only pictures are named. |
| `.eml` `.msg` `.html` | Text, tables, everything attached, and mails attached to the mail. Greeting and signature are left out. |
| `.zip` | Everything in it. |
| WhatsApp export (`.txt` or `.zip`) | One unit per message or sentence. |
| Transcript of a meeting (`.vtt` `.srt`) | What each person said, in sentences. |

Everything else is named: photos, voice messages, videos, old `.doc` and `.xls` files (the tool says how to save them), locked and damaged files.

## When something could not be read
Type its content into a text file with the same name plus `.txt`, for example `whiteboard.jpg.txt`. It then takes the place of the photo.

## Mails
- The date is shown with the subject, because the client's last word counts.
- Short answers between quoted lines keep the question: `Yes (answer to: "Should stock be read-only in CRM?")`.
- Older mails quoted below are kept, marked "older mail, quoted". Often only the last mail of a thread was saved. A sentence that is also in another file counts once.

## Chats
- People are "person 1" and "person 2". Their names are replaced in the messages too, except first names that are also ordinary words. "Mark the deal as won" stays as it is.
- Export the chat *with media*, and put the folder or the `.zip` here. Documents sent in the chat are then read, and each voice message is named once.

## Tables
- Column names are only used if the first row clearly holds names: it is bold, or its cells are words like "field" and "type". Otherwise the rows stay as they are.
- A table with contact or personal data in five or more rows, or with more than 300 rows, is data and not a requirement. The AI sees its column names and the number of rows, nothing else.

## Arabic
Arabic sentences, greetings, numbered lists and file names work. A PDF whose Arabic text comes out backwards is named as not read: ask for the Word file.

## What was tried
Everything above is covered by tests with invented files. `.msg` files were written from Microsoft's description of the format, not by Outlook. If a real file comes out wrong, `project ingest` shows it before anything is planned.

## After an update of this tool
Reading more means that a project's sentences can change: more of them, or with other numbers. If that happens, the approval no longer matches what the client asked for, and the tool asks you to look at the plan and approve it again.
