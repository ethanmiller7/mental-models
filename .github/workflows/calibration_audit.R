args <- commandArgs(trailingOnly = TRUE)
forecasts <- read.delim(file.path(args[1], "probabilities.tsv"))
reference <- read.delim(file.path(args[1], "summary.tsv"))

if (nrow(forecasts) == 0 && nrow(reference) == 0) {
  message("The ledger has no matched settled forecasts for calibration scoring yet.")
  quit(status = 0)
}

if (any(!is.finite(forecasts$probability)) ||
    any(forecasts$probability < 0 | forecasts$probability > 1) ||
    any(!forecasts$outcome %in% c(0, 1))) {
  stop("The calibration sample contains an invalid probability or outcome")
}

sample_key <- paste(forecasts$sport, forecasts$forecast)
reference_key <- paste(reference$sport, reference$forecast)
if (anyDuplicated(reference_key) || !setequal(sample_key, reference_key)) {
  stop("The matched sample groups differ from the reported score groups")
}

for (index in seq_len(nrow(reference))) {
  sample <- forecasts[sample_key == reference_key[index], ]
  probability <- sample$probability
  y <- sample$outcome
  bounded <- pmin(1 - 1e-6, pmax(1e-6, probability))
  brier <- mean((probability - y)^2)
  log_loss <- -mean(dbinom(y, 1, bounded, log = TRUE))
  expected <- reference[index, ]

  if (nrow(sample) != expected$n || abs(brier - expected$brier) > 1e-10 ||
      abs(log_loss - expected$log_loss) > 1e-10) {
    stop(paste("Calibration score mismatch for", reference_key[index]))
  }
}

message(sprintf("Verified %d calibration groups across %d matched forecasts.",
                nrow(reference), nrow(forecasts) / length(unique(forecasts$forecast))))
