-- Durable, render-ready dashboard summaries.
-- Safe to run repeatedly on MySQL 8.0+; application startup performs the
-- same idempotent table check for deployments that do not run SQL files.

CREATE TABLE IF NOT EXISTS `dashboard_chart_summaries` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `commodity` varchar(64) NOT NULL,
  `year` int NOT NULL,
  `period` varchar(16) NOT NULL,
  `schema_version` varchar(64) NOT NULL,
  `payload` json NOT NULL,
  `generated_at` datetime NOT NULL,
  `record_watermark` datetime DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_dashboard_chart_summary_window` (`commodity`, `year`, `period`, `schema_version`),
  KEY `idx_dashboard_chart_summary_revision` (`schema_version`, `generated_at`),
  KEY `ix_dashboard_chart_summaries_commodity` (`commodity`),
  KEY `ix_dashboard_chart_summaries_year` (`year`),
  KEY `ix_dashboard_chart_summaries_period` (`period`),
  KEY `ix_dashboard_chart_summaries_schema_version` (`schema_version`),
  KEY `ix_dashboard_chart_summaries_generated_at` (`generated_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
