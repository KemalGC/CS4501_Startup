resource "aws_cognito_user_pool" "users" {
  name                     = "${local.prefix}-users"
  auto_verified_attributes = ["email"]
  username_attributes      = ["email"]
  # Managed login forwards prompt=select_account to Google. Classic Hosted
  # UI ignores it. Review the Essentials MAU pricing before applying.
  user_pool_tier = "ESSENTIALS"

  account_recovery_setting {
    recovery_mechanism {
      name     = "verified_email"
      priority = 1
    }
  }

  admin_create_user_config {
    allow_admin_create_user_only = true
  }

  user_pool_add_ons {
    advanced_security_mode = "OFF"
  }
}

resource "aws_cognito_identity_provider" "google" {
  user_pool_id  = aws_cognito_user_pool.users.id
  provider_name = "Google"
  provider_type = "Google"

  provider_details = {
    client_id        = var.google_oauth_client_id
    client_secret    = var.google_oauth_client_secret
    authorize_scopes = "openid email profile"
  }

  attribute_mapping = {
    email          = "email"
    email_verified = "email_verified"
    name           = "name"
    # Cognito always maps username to Google's sub; declare it so plans
    # don't try to remove it.
    username = "sub"
  }

  # Cognito populates these Google endpoint fields server-side; ignore them so
  # every plan doesn't show a spurious diff. client_id, client_secret and
  # authorize_scopes remain managed by Terraform.
  lifecycle {
    ignore_changes = [
      provider_details["attributes_url"],
      provider_details["attributes_url_add_attributes"],
      provider_details["authorize_url"],
      provider_details["oidc_issuer"],
      provider_details["token_request_method"],
      provider_details["token_url"],
    ]
  }
}

resource "aws_cognito_user_pool_client" "web" {
  name         = "${local.prefix}-vercel-web"
  user_pool_id = aws_cognito_user_pool.users.id

  generate_secret                      = false
  prevent_user_existence_errors        = "ENABLED"
  enable_token_revocation              = true
  allowed_oauth_flows_user_pool_client = true
  allowed_oauth_flows                  = ["code"]
  allowed_oauth_scopes                 = ["openid", "email", "profile"]
  supported_identity_providers         = [aws_cognito_identity_provider.google.provider_name]
  callback_urls                        = var.cognito_callback_urls
  logout_urls                          = var.cognito_logout_urls
  access_token_validity                = 60
  id_token_validity                    = 60
  refresh_token_validity               = 7

  token_validity_units {
    access_token  = "minutes"
    id_token      = "minutes"
    refresh_token = "days"
  }
}

# Must match the Authorized Redirect URI in Google Cloud OAuth client:
# https://<domain>.auth.us-east-1.amazoncognito.com/oauth2/idpresponse
# Cognito rejects prefixes containing "aws", "amazon" or "cognito", so this
# cannot reuse local.prefix (strokesense-aws-dev).
resource "aws_cognito_user_pool_domain" "login" {
  domain                = "${var.cognito_domain_prefix}-${data.aws_caller_identity.current.account_id}"
  user_pool_id          = aws_cognito_user_pool.users.id
  managed_login_version = 2
}

# App clients created through Terraform/API do not receive managed-login
# branding automatically. Keep the same client, pool, and Google provider.
resource "aws_cognito_managed_login_branding" "web" {
  client_id                   = aws_cognito_user_pool_client.web.id
  user_pool_id                = aws_cognito_user_pool.users.id
  use_cognito_provided_values = true

  depends_on = [aws_cognito_user_pool_domain.login]
}

# Provisioning the group does not grant access. A verified operator must
# manually add the intended existing Cognito user, then allowlist that stable
# user's sub through admin_cognito_subs. Email alone never grants this role.
resource "aws_cognito_user_group" "strokesense_admin" {
  name         = "strokesense-admin"
  description  = "Opt-in private-video review, subject to immutable sub allowlist"
  user_pool_id = aws_cognito_user_pool.users.id
}
