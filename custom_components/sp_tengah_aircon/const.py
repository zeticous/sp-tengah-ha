"""Constants for the SP Tengah Aircon integration."""

DOMAIN = "sp_tengah_aircon"

CONF_ACCOUNT_NO = "account_no"
CONF_AUTHENTICATOR_ID = "authenticator_id"
CONF_ID_TOKEN = "id_token"
CONF_REFRESH_TOKEN = "refresh_token"
CONF_SCOPE = "scope"
CONF_UNITS = "units"

# Auth0 (identity.spdigital.sg) public client values shipped in the SP app.
# The refresh token issued to each user's own login remains their credential.
DEFAULT_CLIENT_ID = "z1tl6I1V6HI201ule9tmSALb97hw8Biu"
DEFAULT_AUDIENCE = "https://profile.up.spdigital.sg/"
LOGIN_SCOPE = "openid profile email user_metadata offline_access"
TOKEN_URL = "https://identity.spdigital.sg/oauth/token"
MFA_AUTHENTICATORS_URL = "https://identity.spdigital.sg/mfa/authenticators"
MFA_CHALLENGE_URL = "https://identity.spdigital.sg/mfa/challenge"

FROSTY_GRAPHQL_URL = "https://b2c.api.spdigital.sg/frosty/graphql"
YGGDRASIL_GRAPHQL_URL = "https://b2c.api.spdigital.sg/yggdrasil/graphql"
FCU_STATUS_URL = "https://b2c.api.spdigital.sg/frosty/fcu_status"
FCU_WS_BASE = (
    "https://sphc-gateway.api.spdigital.sg"
    "/gateway/authenticated/v2/fcu_status_and_control/ws"
)

GET_PAIRED_FCUS_QUERY = (
    "query($utilityAccountNumber: String!) {\n"
    "  getPairedFCUs(utilityAccountNumber: $utilityAccountNumber) {\n"
    "    displayName thingName } }"
)

# No variables: premises/accounts are derived from the access token.
# Cooling-labelled accounts sort first; discovery probes the rest.
PREMISE_DETAILS_QUERY = """query {
  premiseDetails {
    premises {
      accountNo
      active
      signedUp
      accounts {
        accountNo
        accountStatus
        accountType
        system
        ebsAccountNo
        premiseAddressFull
        activeServices
      }
    }
  }
}"""
