namespace OrderService.Application.DTOs
{
    public class LiveQuoteRequest
    {
        // Either live line ids (the agent) or the web cart's products.
        public List<LiveQuoteItem> Items { get; set; } = new();
        public List<OrderService.Application.Services.WebCartLine>? CartItems { get; set; }
        public string? VoucherCode { get; set; }
    }
}
