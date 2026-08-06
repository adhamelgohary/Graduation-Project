-- ============================================================
-- Migration 001 — Missing tables and columns
-- Run against: Health_Guide database
-- ============================================================

-- 1. Add missing `created_by` column to `symptoms` table
ALTER TABLE `symptoms`
  ADD COLUMN `created_by` int(11) DEFAULT NULL
  AFTER `updated_at`;

-- 2. Create missing `user_nutrition_logs` table
CREATE TABLE IF NOT EXISTS `user_nutrition_logs` (
  `log_id`              int(11)       NOT NULL AUTO_INCREMENT,
  `user_id`             int(11)       NOT NULL,
  `log_date`            date          NOT NULL,
  `weight_kg`           decimal(5,2)  DEFAULT NULL,
  `calories_consumed`   int(11)       DEFAULT NULL,
  `water_consumed_ml`   int(11)       DEFAULT NULL,
  `notes`               text          DEFAULT NULL,
  `mood`                enum('great','good','neutral','bad','terrible') DEFAULT NULL,
  `energy_level`        enum('high','medium','low','very_low')          DEFAULT NULL,
  `created_at`          timestamp     NOT NULL DEFAULT current_timestamp(),
  `updated_at`          timestamp     NOT NULL DEFAULT current_timestamp() ON UPDATE current_timestamp(),
  PRIMARY KEY (`log_id`),
  UNIQUE KEY `uq_user_log_date` (`user_id`, `log_date`),
  KEY `idx_user_nutrition_logs_user` (`user_id`),
  CONSTRAINT `fk_unl_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`user_id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
