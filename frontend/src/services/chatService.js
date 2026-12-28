// Simulate an asynchronous response from the AI backend.
export async function sendMessage(message) {
    return new Promise((resolve) => {
      setTimeout(() => {
        const question = message.toLowerCase();
  
        let reply;
  
        if (question.includes('prd')) {
          reply =
            'A Product Requirement Document (PRD) defines the objectives, features and requirements of a product.';
        } else if (question.includes('hello')) {
          reply = 'Hello! How can I assist you today?';
        } else if (question.includes('user story')) {
          reply =
            'A user story describes a feature from the perspective of the end user.';
        } else {
          reply = `You asked: "${message}". This is a simulated AI response.`;
        }
  
        resolve(reply);
      }, 1500);
    });
  }