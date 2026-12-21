# Data

`authors.csv` lists authors with name variants, school of thought (maslak) and Hijri year of death. A book takes its school of thought and century from its author here. Add new authors as new rows.

A commentary (sharh, hashiya) takes the school of thought of its commentator, not of the author of
the book it explains: "شرح سنن ابن ماجہ" is not credited to Imam Ibn Majah. When the commentator is
not in `authors.csv` the school of thought stays unidentified. A translation of a hadith, fiqh,
tafsir or aqaid book that names its translator takes the translator's school of thought the same way.

## uploaders.csv
Uploaders, libraries and channels that archive.org shows as a book's "creator". They are not
authors, so such a book shows no author instead of the uploader's name. Names with a web address,
"library", "media", "channel" and the like are treated as uploaders without being listed.

## corrections.csv
Approved fixes from readers' reports (the comments box on each book page, whose answers go to the
library's Google Sheet; see `FEEDBACK.md`). One row per archive.org identifier; fill only the
fields to change (`title`, `author`, `fann` key, `maslak` key). Applied at the next weekly build.

## titles-ur.csv
Checked Urdu names for books uploaded with Roman/English titles (`identifier,title_ur`).

## telegram.csv
Public Telegram channels whose book posts (PDF/Word/EPUB) are listed, read from the public preview
`https://t.me/s/<channel>`. The `maslak` column is a note only: a book gets a maslak from a matched
author, never from the channel. Groups and private channels have no public preview and cannot be listed.

## scribd.csv
Scribd documents added by hand, one a row: the document address (`https://www.scribd.com/document/<number>/...`),
title, author, language (`ur` or `ar`), fann and maslak (both optional). Scribd's rules do not let a
program search it or read its files, so its books come only from this list. Each opens in Scribd's own
embedded reader on the book page, with a link to the Scribd page.

## gdrive-folders.csv
Public Google Drive folders of books (shared as "anyone with the link"): the folder id from its
address, maslak (optional), lang (optional, otherwise from each title), darsiyat (1 for madrasa
syllabus books) and a note. Every PDF in the folder and its sub-folders is listed; it opens in Drive's
own viewer. A sub-folder's name («نحو», «فقه», «تفسير» ...) gives the fann when the title names none.
