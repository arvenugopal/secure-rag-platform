variable "region" {
  description = "AWS region. Default keeps data in Singapore."
  type        = string
  default     = "ap-southeast-1"
}

variable "environment" {
  description = "Environment name, for example staging or prod."
  type        = string
  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,15}$", var.environment))
    error_message = "Use 2-16 lower-case letters, digits or dashes."
  }
}

variable "vpc_cidr" {
  description = "CIDR block for the VPC."
  type        = string
  default     = "10.40.0.0/16"
}

variable "az_count" {
  description = "Number of availability zones (2 or 3)."
  type        = number
  default     = 3
  validation {
    condition     = var.az_count >= 2 && var.az_count <= 3
    error_message = "az_count must be 2 or 3."
  }
}

variable "single_nat_gateway" {
  description = "One NAT gateway for all zones (cheaper, for non-production)."
  type        = bool
  default     = false
}

variable "allowed_ingress_cidrs" {
  description = "CIDRs allowed to reach the public HTTPS listener."
  type        = list(string)
  default     = ["0.0.0.0/0"]
}

variable "certificate_arn" {
  description = "ACM certificate ARN for the HTTPS listener."
  type        = string
}

variable "image_tag" {
  description = "Immutable container image tag (git SHA) to deploy."
  type        = string
}

variable "api_desired_count" {
  description = "Baseline number of API tasks."
  type        = number
  default     = 2
}

variable "api_max_count" {
  description = "Upper bound for API autoscaling."
  type        = number
  default     = 10
}

variable "worker_desired_count" {
  description = "Number of ingestion worker tasks."
  type        = number
  default     = 1
}

variable "db_min_acu" {
  description = "Aurora Serverless v2 minimum capacity units."
  type        = number
  default     = 0.5
}

variable "db_max_acu" {
  description = "Aurora Serverless v2 maximum capacity units."
  type        = number
  default     = 8
}

variable "db_engine_version" {
  description = "Aurora PostgreSQL engine version (pgvector 0.8 needs 16.6 or later)."
  type        = string
  default     = "16.6"
}

variable "redis_node_type" {
  description = "ElastiCache node type."
  type        = string
  default     = "cache.t4g.small"
}

variable "generation_model_id" {
  description = "Bedrock model or inference profile used for answers."
  type        = string
  default     = "apac.anthropic.claude-haiku-4-5"
}

variable "embedding_model_id" {
  description = "Bedrock embedding model."
  type        = string
  default     = "amazon.titan-embed-text-v2:0"
}

variable "alarm_email" {
  description = "Optional e-mail subscribed to operational alarms."
  type        = string
  default     = ""
}

variable "deletion_protection" {
  description = "Protect the database and load balancer from deletion."
  type        = bool
  default     = true
}
