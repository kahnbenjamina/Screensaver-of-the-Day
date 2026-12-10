import os
import pandas as pd
import sqlite3
import sys

from atproto import Client, Request, client_utils, models
from datetime import datetime
from dotenv import load_dotenv
from httpx import Timeout
from pathlib import Path

from bluesky import *
from emailrecap import sendEmail
from youtube import *


pathdir = Path(__file__).parent

env_path = Path.joinpath(pathdir, '.env')
load_dotenv(dotenv_path=env_path)

date = datetime.today().strftime('%Y-%m-%d') # for posting
dbdate = f"{datetime.now():%B %-d}" # for database checking

# in the event Bluesky cannot be connected to, break early so the database is not affected
try:
    client = bskyconn(pathdir)
except:
    sys.exit("Connection to Bluesky failed.")

# place .db file in root directory of project
conn = sqlite3.connect(Path.joinpath(pathdir, 'ScreensaverOTD.db'))
conn.row_factory = sqlite3.Row
cur = conn.cursor()

def runQuery(queryStr):
    query = cur.execute(queryStr)
    output = query.fetchone()
    return output

def getSaver(newQuery, fullQuery, updQuery):
    # attemps to select new (not uploaded to youtube yet) screensavers first
    output = runQuery(newQuery)

    # attemps to select a previously uploaded, but unused in this cycle screensaver
    if output is None:
        output = runQuery(fullQuery)

    # if all screensavers have been used in this cycle, reset the used column for the specified pool in updQuery and reselect starting from the unuploaded ones
    if output is None:       
        cur.execute(updQuery)
        output = runQuery(newQuery)

    # if the cycle is brand new and there are no unuploaded screensavers
    if output is None:
        output = runQuery(fullQuery)
    
    return output

# determines if today is a holiday in the database
holiday = runQuery(f"SELECT * FROM holidays WHERE date = '{dbdate}' AND active=1")

# selects saver and uploads it to bluesky
if holiday is None: # normal day (no tags)
    newQuery = "SELECT * FROM scrnsvrotd WHERE active=1 AND used=0 AND tags IS NULL AND ytid IS NULL ORDER BY RANDOM()"
    fullQuery = "SELECT * FROM scrnsvrotd WHERE active=1 AND used=0 AND tags IS NULL ORDER BY RANDOM()"
    updQuery = "UPDATE scrnsvrotd SET used = 0 WHERE used = 1 AND tags IS NULL"
    output = getSaver(newQuery, fullQuery, updQuery)
    bskyupload(output, date, pathdir, client, None)
else: # holiday
    newQuery = f"SELECT * FROM scrnsvrotd WHERE active=1 AND used=0 AND tags LIKE '%{holiday['tag']}%' AND ytid IS NULL ORDER BY RANDOM()"
    fullQuery = f"SELECT * FROM scrnsvrotd WHERE active=1 AND used=0 AND tags LIKE '%{holiday['tag']}%' ORDER BY RANDOM()"
    updQuery = f"UPDATE scrnsvrotd SET used = 0 WHERE used = 1 AND tags LIKE '%{holiday['tag']}%'"
    output = getSaver(newQuery, fullQuery, updQuery)
    bskyupload(output, date, pathdir, client, holiday['message'])

# if the video hasn't been uploaded to YouTube yet
if output['ytid'] is None:
    try: # saves the id of the video to the database
        id = ytupload(output, pathdir)
        cur.execute(f"UPDATE scrnsvrotd SET used = 1, lastused = '{date}', timesused = {output['timesused']+1}, ytid = '{id}' WHERE key = '{output['key']}'")
    except Exception as e: # if the video can't be uploaded, don't break the database
        print(f"YouTube video upload failed due to: {e}")
        cur.execute(f"UPDATE scrnsvrotd SET used = 1, lastused = '{date}', timesused = {output['timesused']+1} WHERE key = '{output['key']}'")
else: # do not upload if an instance of the video has already been uploaded
    cur.execute(f"UPDATE scrnsvrotd SET used = 1, lastused = '{date}', timesused = {output['timesused']+1} WHERE key = '{output['key']}'")

# if today is a holiday
if holiday is not None:
    cur.execute(f"UPDATE holidays SET lastused = '{date}', timesused = {holiday['timesused']+1} WHERE date = '{holiday['date']}'")

# only runs analytics related tasks once a week (on Sundays)
if datetime.today().weekday() == 6:
    try:
        notifs = bskynotifs(client)
        dms = bskydms(client)
        notifs.extend([len(dms), len(pd.unique(dms['sender'])), len(dms[dms['newConvo'] == True])])
        notifs = str(notifs).replace('[', '(').replace(']', ')')
        cur.execute(f"INSERT INTO bskystats VALUES {notifs}")
    except Exception as e:
        print(f"Bluesky data pull failed due to {e}")

    try:
        ytstats = ytanalytics(pathdir)['rows']
        cur.executemany("INSERT OR REPLACE INTO ytstats VALUES(?,?,?,?,?,?,?,?,?,?,?,?);", ytstats)
        # the above statement has a bug where it still inputs duplicate rows depsite "REPLACE," so the below statement removes duplicate entries
        # TO DO: figure out how to handle this more elegantly in one statement
        cur.execute("DELETE FROM ytstats WHERE rowid NOT IN (SELECT MIN(rowid) FROM ytstats GROUP BY date)")
    except Exception as e:
        print(f"YouTube data pull failed due to {e}")

    conn.commit() # commits newly pulled data so the new data can be queried

    # attempts to receive last two weeks for both datasets
    ytquery = pd.read_sql_query(f"SELECT * FROM ytstats ORDER BY date DESC LIMIT 14", conn) # picks the most recent two weeks of results
    bskyquery = pd.read_sql_query(f"SELECT * FROM bskystats ORDER BY weekEndingOn DESC LIMIT 2", conn) # picks the most recent two weeks regardless of when the last pull was

    if not ytquery.empty and not bskyquery.empty:
        sendEmail(ytquery, bskyquery, dms)

conn.commit()
conn.close()
