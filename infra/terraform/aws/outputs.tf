output "api_url" {
  description = "Load balancer DNS name. Point your domain's CNAME here."
  value       = aws_lb.api.dns_name
}

output "ecr_repository_url" {
  description = "Push images here, tagged with the git SHA."
  value       = aws_ecr_repository.app.repository_url
}

output "db_cluster_endpoint" {
  description = "Aurora writer endpoint (private)."
  value       = aws_rds_cluster.db.endpoint
}

output "db_owner_secret_arn" {
  description = "Secrets Manager ARN of the RDS-managed owner credentials, used by the migration job."
  value       = aws_rds_cluster.db.master_user_secret[0].secret_arn
}

output "runtime_db_secret_arn" {
  description = "Secret the migration job fills with the rag_app runtime connection string."
  value       = aws_secretsmanager_secret.runtime_db.arn
}

output "documents_bucket" {
  description = "Private S3 bucket for uploaded originals."
  value       = aws_s3_bucket.documents.bucket
}
