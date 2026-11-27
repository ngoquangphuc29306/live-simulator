using System.ComponentModel.DataAnnotations;

namespace OrderService.Application.DTOs
{
    public class LiveQuoteRequest
    {
        [Required]
        public List<LiveQuoteItem> Items { get; set; } = new();
        public string? VoucherCode { get; set; }
    }
}
