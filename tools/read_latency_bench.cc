// read_latency_bench - serial READ microbenchmark for the two transports.
//
// The strategy comparison in docs/real-data-rdma-report.md assumes a linear cost
// model T = ops * alpha + bytes / B_eff.  alpha was only ever *fitted* from two
// end-to-end points (B1 vs B3), which is fragile: the same fit over-predicted
// B2 by 2.3x.  This tool measures the two terms directly by issuing serial
// reads of a fixed size at pseudo-random offsets inside the index region, so the
// fixed cost (alpha) and the effective bandwidth (B_eff) can be separated.
//
// It also measures the same offsets over mmap, so the difference between the
// two rows is the network/verbs part rather than the local pread part.
//
// Usage:
//   read_latency_bench --transport mmap --index idx.bin
//   read_latency_bench --transport rdma --host 127.0.0.1 --port 18515
//                      --ib-device mlx5_0 --ib-port 1 --index idx.bin
//
// --index is only used to bound the random offsets (and to stat the file size);
// in RDMA mode the bytes come from the remote registered region.
#include "rdma_hnsw/transport/mmap_transport.h"
#include "rdma_hnsw/transport/rdma_transport.h"
#include "rdma_hnsw/transport/transport.h"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <cstdlib>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <memory>
#include <random>
#include <span>
#include <sstream>
#include <stdexcept>
#include <string>
#include <vector>

namespace {

struct Options {
  std::string transport = "mmap";
  std::string index;
  std::string host = "127.0.0.1";
  std::string ib_device = "mlx5_0";
  std::size_t port = 18515;
  std::size_t ib_port = 1;
  std::vector<std::size_t> sizes{4, 8, 20, 36, 68, 132, 536, 1024, 8192};
  std::size_t ops = 2000;
  std::size_t batches = 5;
  std::size_t warmup = 200;
  std::uint32_t seed = 42;
  std::string csv;
  std::string label = "bench";
};

[[noreturn]] void usage(const char *why) {
  std::cerr << "error: " << why << "\n"
            << "usage: read_latency_bench --transport mmap|rdma --index FILE\n"
            << "         [--host H] [--port P] [--ib-device D] [--ib-port N]\n"
            << "         [--sizes 4,8,20,36,68,132,536,1024,8192]\n"
            << "         [--ops N] [--batches N] [--warmup N] [--seed N]\n"
            << "         [--csv FILE] [--label TEXT]\n";
  std::exit(2);
}

std::size_t parse_size(const std::string &text) {
  try {
    const auto value = std::stoull(text);
    if (value == 0)
      usage("size must be positive");
    return static_cast<std::size_t>(value);
  } catch (const std::exception &) {
    usage(("not a number: " + text).c_str());
  }
}

std::vector<std::size_t> parse_list(const std::string &text) {
  std::vector<std::size_t> values;
  std::size_t start = 0;
  while (start <= text.size()) {
    const auto comma = text.find(',', start);
    const auto piece = text.substr(start, comma == std::string::npos
                                              ? std::string::npos
                                              : comma - start);
    if (!piece.empty())
      values.push_back(parse_size(piece));
    if (comma == std::string::npos)
      break;
    start = comma + 1;
  }
  if (values.empty())
    usage("--sizes needs at least one size");
  return values;
}

Options parse(int argc, char **argv) {
  Options o;
  for (int i = 1; i < argc; ++i) {
    const std::string a = argv[i];
    const auto next = [&](const char *name) -> std::string {
      if (i + 1 >= argc)
        usage((std::string(name) + " needs a value").c_str());
      return argv[++i];
    };
    if (a == "--transport")
      o.transport = next("--transport");
    else if (a == "--index")
      o.index = next("--index");
    else if (a == "--host")
      o.host = next("--host");
    else if (a == "--port")
      o.port = parse_size(next("--port"));
    else if (a == "--ib-device")
      o.ib_device = next("--ib-device");
    else if (a == "--ib-port")
      o.ib_port = parse_size(next("--ib-port"));
    else if (a == "--sizes")
      o.sizes = parse_list(next("--sizes"));
    else if (a == "--ops")
      o.ops = parse_size(next("--ops"));
    else if (a == "--batches")
      o.batches = parse_size(next("--batches"));
    else if (a == "--warmup")
      o.warmup = parse_size(next("--warmup"));
    else if (a == "--seed")
      o.seed = static_cast<std::uint32_t>(parse_size(next("--seed")));
    else if (a == "--csv")
      o.csv = next("--csv");
    else if (a == "--label")
      o.label = next("--label");
    else if (a == "-h" || a == "--help")
      usage("help requested");
    else
      usage(("unknown argument: " + a).c_str());
  }
  if (o.transport != "mmap" && o.transport != "rdma")
    usage("--transport must be mmap or rdma");
  if (o.index.empty())
    usage("--index is required (bounds the random offsets)");
  return o;
}

std::uint64_t file_size(const std::string &path) {
  std::ifstream in(path, std::ios::binary | std::ios::ate);
  if (!in)
    throw std::runtime_error("cannot open " + path);
  const auto size = static_cast<std::uint64_t>(in.tellg());
  if (size == 0)
    throw std::runtime_error("empty file: " + path);
  return size;
}

double percentile(std::vector<double> values, double q) {
  if (values.empty())
    return 0.0;
  std::sort(values.begin(), values.end());
  const auto rank = q * static_cast<double>(values.size() - 1);
  const auto low = static_cast<std::size_t>(std::floor(rank));
  const auto high = static_cast<std::size_t>(std::ceil(rank));
  if (low == high)
    return values[low];
  const auto frac = rank - static_cast<double>(low);
  return values[low] * (1.0 - frac) + values[high] * frac;
}

struct Sample {
  std::size_t size{};
  double mean_us{};
  double p50_us{};
  double p99_us{};
  double min_us{};
};

} // namespace

int main(int argc, char **argv) {
  const Options o = parse(argc, argv);
  const auto total_bytes = file_size(o.index);

  std::unique_ptr<rdma_hnsw::RemoteTransport> transport;
  if (o.transport == "rdma") {
    transport = rdma_hnsw::make_rdma_client(o.host, o.port, o.ib_device,
                                            static_cast<int>(o.ib_port));
  } else {
    transport = rdma_hnsw::make_mmap_transport(o.index, false);
  }

  using clock = std::chrono::steady_clock;
  std::vector<std::byte> buffer;
  const auto issue = [&](std::size_t size, std::uint64_t offset) -> double {
    buffer.resize(size);
    const auto start = clock::now();
    const auto result = transport->read(
        {static_cast<rdma_hnsw::Offset>(offset), 0},
        std::span<std::byte>(buffer.data(), size));
    const auto stop = clock::now();
    if (!result.ok || result.bytes != size)
      throw std::runtime_error("read of " + std::to_string(size) +
                               " bytes at " + std::to_string(offset) +
                               " failed: " +
                               (result.error.empty() ? "short read"
                                                     : result.error));
    return std::chrono::duration<double, std::micro>(stop - start).count();
  };

  // Warm up the connection and the client-side staging buffer.
  for (std::size_t i = 0; i < o.warmup; ++i)
    (void)issue(64, (total_bytes / 2) & ~std::uint64_t{63});

  std::vector<Sample> samples;
  samples.reserve(o.sizes.size());
  std::vector<std::string> csv_rows;
  csv_rows.push_back("transport,label,size,batch,mean_us,p50_us,p99_us,min_us");

  for (std::size_t index = 0; index < o.sizes.size(); ++index) {
    const auto size = o.sizes[index];
    if (size >= total_bytes)
      throw std::runtime_error("size " + std::to_string(size) +
                               " does not fit in the index region");
    // Identical offset sequence for every transport and every batch repeat, so
    // mmap and RDMA rows are paired sample by sample.
    std::mt19937_64 gen(o.seed + index * 7919ull);
    std::uniform_int_distribution<std::uint64_t> pick(0,
                                                      total_bytes - size - 1);
    std::vector<std::uint64_t> offsets(o.ops);
    for (auto &value : offsets)
      value = pick(gen);

    std::vector<double> batch_means;
    std::vector<double> all;
    all.reserve(o.ops * o.batches);
    for (std::size_t batch = 0; batch < o.batches; ++batch) {
      std::vector<double> latencies;
      latencies.reserve(o.ops);
      for (const auto offset : offsets)
        latencies.push_back(issue(size, offset));
      double sum = 0.0;
      for (const auto value : latencies)
        sum += value;
      batch_means.push_back(sum / static_cast<double>(latencies.size()));
      all.insert(all.end(), latencies.begin(), latencies.end());
      std::ostringstream row;
      row << o.transport << ',' << o.label << ',' << size << ',' << batch << ','
          << std::fixed << std::setprecision(3) << batch_means.back() << ','
          << percentile(latencies, 0.50) << ',' << percentile(latencies, 0.99)
          << ',' << *std::min_element(latencies.begin(), latencies.end());
      csv_rows.push_back(row.str());
    }
    Sample s;
    s.size = size;
    s.mean_us = batch_means.front();
    for (const auto value : batch_means)
      s.mean_us = std::min(s.mean_us, value); // best batch = least polluted
    s.p50_us = percentile(all, 0.50);
    s.p99_us = percentile(all, 0.99);
    s.min_us = *std::min_element(all.begin(), all.end());
    samples.push_back(s);
  }

  // Least squares fit of mean_us = alpha + size / B_eff over all sizes.
  double n = 0, sx = 0, sy = 0, sxx = 0, sxy = 0;
  for (const auto &s : samples) {
    const double x = static_cast<double>(s.size);
    n += 1;
    sx += x;
    sy += s.mean_us;
    sxx += x * x;
    sxy += x * s.mean_us;
  }
  const double denom = n * sxx - sx * sx;
  const double slope = denom == 0 ? 0.0 : (n * sxy - sx * sy) / denom;
  const double alpha = n == 0 ? 0.0 : (sy - slope * sx) / n;

  std::cout << "== read_latency_bench (" << o.transport << ", label=" << o.label
            << ") ==\n";
  std::cout << "index=" << o.index << " bytes=" << total_bytes
            << " ops/size=" << o.ops << " batches=" << o.batches << "\n";
  std::cout << std::left << std::setw(10) << "size" << std::setw(12)
            << "mean_us" << std::setw(10) << "p50_us" << std::setw(10)
            << "p99_us" << std::setw(10) << "min_us" << "MB/s\n";
  for (const auto &s : samples) {
    const double mbps = s.mean_us > 0
                            ? static_cast<double>(s.size) / s.mean_us
                            : 0.0;
    std::cout << std::left << std::setw(10) << s.size << std::fixed
              << std::setprecision(2) << std::setw(12) << s.mean_us
              << std::setw(10) << s.p50_us << std::setw(10) << s.p99_us
              << std::setw(10) << s.min_us << std::setprecision(1) << mbps
              << "\n";
  }
  std::cout << "fit: alpha=" << std::fixed << std::setprecision(3) << alpha
            << " us  B_eff=" << std::setprecision(2)
            << (slope > 0 ? 1.0 / slope : 0.0) << " MB/s  (slope=" << slope
            << " us/byte)\n";
  std::cout << "stats: read_ops=" << transport->stats().read_ops.load()
            << " read_bytes=" << transport->stats().read_bytes.load() << "\n";

  if (!o.csv.empty()) {
    std::ofstream out(o.csv, std::ios::app);
    if (!out)
      throw std::runtime_error("cannot write " + o.csv);
    for (const auto &row : csv_rows)
      out << row << '\n';
  }
  return 0;
}
