import os

PILOT_ID = 10068
EXPERIMENT_ID = "673b8830-083f-11ed-97cd-455d570d66ba"
DATA_SERVER_URL = os.environ.get("NISC_DATA_SERVER_URL", "https://naapi2-external.bidgely.com")

# Jira (Basic Auth: email + API token, per Atlassian's documented standard -
# generate at https://id.atlassian.com/manage-profile/security/api-tokens)
JIRA_BASE_URL = os.environ.get("NISC_JIRA_BASE_URL", "https://bidgely.atlassian.net")
JIRA_EMAIL = os.environ.get("NISC_JIRA_EMAIL")
JIRA_API_TOKEN = os.environ.get("NISC_JIRA_API_TOKEN")
