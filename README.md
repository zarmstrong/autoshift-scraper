# Overview
Script aimed at scraping SHiFT Codes from websites, currently all provided from the great work done at  https://mentalmars.com.  Current webpages scraped include: 
- [Borderlands](https://mentalmars.com/game-news/borderlands-golden-keys/)
- [Borderlands 2](https://mentalmars.com/game-news/borderlands-2-golden-keys/)
- [Borderlands 3](https://mentalmars.com/game-news/borderlands-3-golden-keys/)
- [Borderlands 4](https://mentalmars.com/game-news/borderlands-4-shift-codes/)
- [Borderlands The Pre-Sequel](https://mentalmars.com/game-news/bltps-golden-keys/)
- [Tiny Tina's Wonderlands](https://mentalmars.com/game-news/tiny-tinas-wonderlands-shift-codes)

Instead of publishing this as part of [Fabbi's autoshift](https://github.com/Fabbi/autoshift), this is aimed at publishing a machine readable file that can be hit by autoshift.  This reduces the load on mentalmars as it's likely not ok to have swarms of autoshifts scraping their website.  Instead codes are published to the repo here: 
 - https://github.com/ugoogalizer/autoshift-codes
With a direct link here: 
 - https://raw.githubusercontent.com/ugoogalizer/autoshift-codes/main/shiftcodes.json


## Intent 

This script has been setup with the intent that other webpages could be scraped. The Python Dictionary `webpages` can be used to customise the webpage, the tables and their contents. This may need adjusting as mentalmars' website updates over time.

TODO List: 
- [x] Scrape mentalmars
- [x] output into a autoshift compatible json file format
- [ ] change to find `table` tags in `figure` tags to reduce noise in webpage
- [x] publish to GitHub [here](https://raw.githubusercontent.com/ugoogalizer/autoshift-codes/main/shiftcodes.json)
- [x] dockerise and schedule
- [x] identify expired codes on website (strikethrough)
- [ ] identify expired codes by date


# Use
## Command Line Use
``` bash
# If only generating locally
python ./autoshift_scraper.py 

# If pushing to GitHub:
python ./autoshift_scraper.py --user GITHUB_USERNAME --repo GITHUB_REPOSITORY_NAME --token GITHUB_AUTHTOKEN

# If scheduling: 
python ./autoshift_scraper.py --schedule 5 # redeem every 5 hours
```

## Source fetch failures

All source-page GETs (MentalMars, Polygon, IGN and xsmash) share one fetch
helper with explicit **5-second connect** and **15-second read inactivity**
timeouts and `User-Agent: autoshift-scraper/1.0`. A connection error or timeout
gets **at most 3 total attempts**, including interrupted response bodies that
Requests reports as `ChunkedEncodingError`, waiting **1 second then 2 seconds** between
attempts (3 seconds total backoff). There is no additional retry adapter.
TLS and proxy errors, HTTP errors (including 429 and 5xx), invalid URLs and redirect-limit
errors fail immediately; they are not retried. HTTP status is checked before
reading the response body, so a rejected request's broken body cannot cause a
retry. Parsing never triggers a fetch retry. These are Requests inactivity
timeouts, not a total wall-clock deadline;
DNS resolution and a server that keeps sending data can take longer.

An unrecovered fetch from **any** source raises `SourceFetchError`, stops the
run unsuccessfully and prevents publishing partial scrape results. This includes
the supplementary BL4 sources, which previously swallowed request failures.
Their existing best-effort parser-error/empty-page behavior is unchanged, as are
the output schema and carry-forward logic. Fetching runs outside parser fallback;
unexpected fetch-library exceptions are sanitized fatal errors, never retried.
Migrations are prepared in memory and
saved with the final successful scrape, so an aborted run leaves legacy files
unchanged and the next run can still publish a migration-only update.
With `--schedule`, a failed initial scrape exits before starting the scheduler
(the existing startup behavior); a later scheduled job failure leaves the
scheduler running for the next interval. Fetch diagnostics identify the source,
attempt and exception type (plus HTTP status when available), without logging
URL userinfo, query strings, fragments or raw request exception messages.

`python -m pytest tests/ -q` runs the regression tests entirely offline, using
fixture responses, patched HTTP calls and fake sleeps. No source requests or
publication credentials are needed.

## Docker Use

The following docker environment variables are in use: 

| Environment Variable | Use |
| -------------------- | --- |
| GITHUB_USER | The username that owns the GitHub repo to commit to | 
| GITHUB_REPO | The name of the GitHub repository to commit to
| GITHUB_TOKEN | The GitHub fine-grained personal access token -- see below for more details | 
| PARSER_ARGS | (Optional) Additional parameters to pass in, like "--schedule 2 --verbose" |

Example: 
``` bash
docker run -d -t -i \
-e GITHUB_USER='ugoogalizer' \ 
-e GITHUB_REPO='autoshift-codes' \
-e GITHUB_TOKEN='github_pat_***' \
-e PARSER_ARGS='--verbose --schedule 2' \
-v autoshift:/autoshift/data \
--name autoshift-scraper \
zacharmstrong/autoshift-scraper:latest
```
Example localhost build image: 
``` bash
docker run -d -t -i \
-e GITHUB_USER='zacharmstrong' \
-e GITHUB_REPO='autoshift-codes' \
-e GITHUB_TOKEN='github_pat_***' \
-e PARSER_ARGS='--verbose --schedule 2' \
-v autoshift:/autoshift/data \
--name autoshift-scraper \
localhost/autoshift-scraper:latest

```

## Kubernetes Use

Example Deployment file

``` yaml

--- # deployment
apiVersion: apps/v1
kind: Deployment
metadata:
  labels:
    app: autoshift-scraper
  name: autoshift-scraper
#  namespace: autoshift
spec:
  selector:
    matchLabels:
      app: autoshift-scraper
  revisionHistoryLimit: 0
  template:
    metadata:
      labels:
        app: autoshift-scraper
    spec:
      containers:
        - name: autoshift-scraper
          image: zacharmstrong/autoshift-scraper:latest
          imagePullPolicy: IfNotPresent
          env:
            - name: GITHUB_USER
              value: "zarmstrong"
            - name: GITHUB_REPO
              value: "autoshift-codes"
            - name: GITHUB_TOKEN
              valueFrom:
                secretKeyRef:
                  name: autoshift-scraper-secret
                  key: githubtoken
            - name: PARSER_ARGS
              value: "--schedule 2"
          resources:
            requests:
              cpu: 100m
              memory: 100Mi
            limits:
              cpu: "100m"
              memory: "500Mi"
          volumeMounts:
            - mountPath: /autoshift-scraper/data
              name: autoshift-scraper-pv
      volumes:
        - name: autoshift-scraper-pv
          # If this is NFS backed, you may have to add the nolock mount option to the storage class
          persistentVolumeClaim:
            claimName: autoshift-scraper-pvc
---
apiVersion: v1
kind: PersistentVolumeClaim
# If this is NFS backed, you may have to add the nolock mount option to the storage class
metadata:
  name: autoshift-scraper-pvc
#  namespace: autoshift
spec:
  storageClassName: managed-nfs-storage-retain
  accessModes:
    - ReadWriteMany
  resources:
    requests:
      storage: 10Mi


# kubectl create namespace autoshift
# kubectl config set-context --current --namespace=autoshift
# kubectl create secret generic autoshift-scraper-secret --from-literal=githubtoken='XXX' 

# To get the username and password use: 
# kubectl get secret autoshift-scraper-secret -o jsonpath="{.data.githubtoken}" | base64 -d

```

# Configuring GitHub connectivity

Need to create a new fine-grained personal access token, with access to the only the destination repo and Read & Write access to "Contents"

The token should look something like 

```
github_pat_11p9ou8easrhsgp98sepfg97gUS98hu7ASFuASFDNOANSFDASF ... (but much longer)
```


# Setting up development environment


## Original setup

``` bash
# setup venv
python3 -m venv .venv
source ./.venv/bin/activate

# install packages
pip install requests bs4 html5lib PyGithub APScheduler

pip freeze > requirements.txt
```

## Docker Container Image Build

``` bash

# Once off setup: 
git clone TODO

# Personal parameters
export HARBORURL=harbor.test.com

git pull

#Set Build Parameters
export VERSIONTAG=0.7

#Build the Image
docker build -t autoshift-scraper:latest -t autoshift-scraper:${VERSIONTAG} . 

#Get the image name, it will be something like 41d81c9c2d99: 
export IMAGE=$(docker images -q autoshift-scraper:latest)
echo ${IMAGE}

#Tag and Push the image into local harbor
docker login ${HARBORURL}:443
docker tag ${IMAGE} ${HARBORURL}:443/autoshift/autoshift-scraper:latest
docker tag ${IMAGE} ${HARBORURL}:443/autoshift/autoshift-scraper:${VERSIONTAG}
docker push ${HARBORURL}:443/autoshift/autoshift-scraper:latest
docker push ${HARBORURL}:443/autoshift/autoshift-scraper:${VERSIONTAG}

#Tag and Push the image to public docker hub repo
docker login -u ugoogalizer docker.io/ugoogalizer/autoshift-scraper
docker tag ${IMAGE} docker.io/ugoogalizer/autoshift-scraper:latest
docker tag ${IMAGE} docker.io/ugoogalizer/autoshift-scraper:${VERSIONTAG}
docker push docker.io/ugoogalizer/autoshift-scraper:latest
docker push docker.io/ugoogalizer/autoshift-scraper:${VERSIONTAG}

```

# Testing

Unit tests are provided for the main parser logic, including the MentalMars and Polygon Borderlands 4 scrapers.

## Running the tests

1. Install test dependencies (pytest):
   ```bash
   pip install pytest
   ```

2. Run all tests from the project root:
   ```bash
   pytest
   ```

3. To run a specific test file:
   ```bash
   pytest tests/test_parsers.py
   ```

## What is tested

- Extraction and normalization of codes from sample HTML for both MentalMars and Polygon BL4 sources.
- Handling of invalid or duplicate codes.
- Error handling for missing or malformed HTML.

Test files are located in the `tests/` directory.

## Mark codes as expired (local helper)

A small helper script is included to mark one or more codes as expired in data/shiftcodes.json:

Usage:
```bash
# mark a single code (sets expires to now UTC)
python mark_expired.py BHRBJ-ZWHT3-W6JBK-BT3BB-CW3ZK

# mark multiple codes
python mark_expired.py CODE1 CODE2 CODE3

# set explicit expires timestamp (ISO)
python mark_expired.py CODE1 --expires "2025-09-26T04:19:00+00:00"
```

Upload updated file to GitHub:
- To have the script push the updated shiftcodes.json back to the repository, provide GitHub credentials when running:
```bash
python mark_expired.py CODE1 --user your-gh-username --repo your-repo-name --token your_fine_grained_token
```
The script will attempt to update `shiftcodes.json` on the `main` branch (it will create the file if missing).